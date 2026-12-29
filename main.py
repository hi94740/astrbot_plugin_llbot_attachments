"""AstrBot v4.30.5 OneBot 11 bridge. Only explicitly selected sessions."""
import asyncio
from collections import OrderedDict
from pathlib import Path

from astrbot.api import logger
from astrbot.api.star import Star, Context
from astrbot.api.event import filter
from astrbot.api.message_components import File, Plain
from astrbot.core.platform.astr_message_event import current_message_event
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import AiocqhttpMessageEvent
from astrbot.core.utils.astrbot_path import get_astrbot_workspaces_path

from .bridge import session_parts, workspace, send_file, safe_name, download_bounded, save_received, MAX_BYTES

class AttachmentBridge(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.context = context
        self.config = config or {}
        self.platform_id = str(self.config.get("platform_id",""))
        self.allowed = set()
        for origin in self.config.get("allowed_sessions", []):
            try:
                if session_parts(origin)[0] == self.platform_id:
                    self.allowed.add(origin)
            except ValueError:
                continue
        self.active = bool(self.config.get("enabled",False) and self.platform_id and self.allowed)
        self.maximum = min(MAX_BYTES,max(1024*1024,int(self.config.get("max_file_mib",8))*1024*1024))
        self.domains = tuple(str(d).lower().strip(".") for d in self.config.get("receive_domains",["qq.com","qpic.cn","gtimg.cn"]) if d)
        self.receiving = bool(self.config.get("receive_enabled", True))
        self.lookup = OrderedDict()
        self.lock = asyncio.Lock()
        self.original = None
        self.wrapper = None

    async def initialize(self):
        if not self.active:
            return
        self.original = AiocqhttpMessageEvent.__dict__["send_message"]
        original = self.original.__get__(None,AiocqhttpMessageEvent)
        plugin = self
        async def wrapped(cls, bot, message_chain, event=None, is_group=False, session_id=None):
            adapter = plugin.context.get_platform_inst(plugin.platform_id)
            kind = "GroupMessage" if is_group else "FriendMessage"
            origin = f"{plugin.platform_id}:{kind}:{session_id}"
            chain = list(message_chain.chain or [])
            if not plugin.active or not adapter or getattr(adapter,"bot",None) is not bot or origin not in plugin.allowed or not any(isinstance(c,File) for c in chain):
                return await original(bot,message_chain,event,is_group,session_id)
            # For LLM/context sending require the actual current event's same
            # origin; for normal event.send use its trusted OneBot raw event.
            current = current_message_event.get()
            if current is not None:
                if current.unified_msg_origin != origin:
                    raise ValueError("Cross-session file transfer denied")
                self_id = str(current.get_self_id())
            elif event is not None and str(event.get("group_id" if is_group else "user_id","")) == str(session_id):
                self_id = str(event.get("self_id",""))
            else:
                raise ValueError("Missing originating event for file transfer")
            root = workspace(get_astrbot_workspaces_path(),origin)
            # Preserve order. Never retry entire chain after partial delivery.
            pending = []
            for component in chain:
                if not isinstance(component,File):
                    pending.append(component)
                    continue
                if pending:
                    await original(bot,message_chain.derive(pending),event,is_group,session_id)
                    pending=[]
                path = getattr(component,"file_",None)
                if not path or getattr(component,"url",None):
                    raise ValueError("Only current workspace local files are supported")
                result = await send_file(bot,root,origin,path,getattr(component,"name",None),plugin.maximum,self_id)
                logger.info("LLBot attachment upload confirmed by action: size=%s",result["size"])
            if pending:
                await original(bot,message_chain.derive(pending),event,is_group,session_id)
        self.wrapper=classmethod(wrapped)
        AiocqhttpMessageEvent.send_message=self.wrapper
        logger.info("LLBot attachment bridge enabled for %d explicitly allowed sessions",len(self.allowed))

    async def terminate(self):
        self.active=False
        if self.wrapper is not None and AiocqhttpMessageEvent.__dict__.get("send_message") is self.wrapper:
            AiocqhttpMessageEvent.send_message=self.original

    @filter.event_message_type(filter.EventMessageType.ALL, priority=1000)
    async def receive(self,event):
        origin=event.unified_msg_origin
        if not self.active or not self.receiving or origin not in self.allowed or event.get_platform_name()!="aiocqhttp":
            return
        raw=getattr(event.message_obj,"raw_message",None)
        if not isinstance(raw,dict) or str(event.get_sender_id())==str(event.get_self_id()):
            return
        adapter=self.context.get_platform_inst(self.platform_id)
        if not adapter or getattr(event,"bot",None) is not adapter.bot:
            return
        _,kind,target=session_parts(origin)
        if str(raw.get("self_id",""))!=str(event.get_self_id()) or str(raw.get("group_id" if kind=="GroupMessage" else "user_id",""))!=target:
            return
        candidates=[]
        notice=kind=="GroupMessage" and raw.get("notice_type")=="group_upload"
        if notice:
            f=raw.get("file") or {}
            candidates.append((f.get("id"),f.get("name"),f.get("size")))
        elif raw.get("post_type")=="message":
            for item in raw.get("message") or []:
                if isinstance(item,dict) and item.get("type")=="file":
                    f=item.get("data") or {}
                    candidates.append((f.get("file_id"),f.get("file_name") or f.get("name") or f.get("file"),f.get("file_size") or f.get("size")))
        if not candidates:return
        root=workspace(get_astrbot_workspaces_path(),origin)
        for file_id,name,size in candidates[:3]:
            if not isinstance(file_id,str) or not file_id or len(file_id)>512:continue
            try:
                name=safe_name(name)
                if size is not None and int(size)>self.maximum:continue
                key=(origin,file_id)
                async with self.lock:
                    if key in self.lookup:
                        # A notice and a message can describe the same object.
                        # Reuse its saved File path for a real message, without
                        # adding a second synthetic notice or downloading again.
                        if not notice:
                            relative=self.lookup[key]
                            for part in event.message_obj.message:
                                if isinstance(part,File) and getattr(part,"name",None)==name:
                                    part.url=None
                                    part.file_=str(root/relative)
                        continue
                    params={"file_id":file_id,"self_id":int(event.get_self_id())}
                    if kind=="GroupMessage":params["group_id"]=int(target)
                    result=await adapter.bot.call_action("get_group_file_url" if kind=="GroupMessage" else "get_private_file_url",**params)
                    url=result.get("url") if isinstance(result,dict) else None
                    if not isinstance(url,str):continue
                    data=await download_bounded(url,self.maximum,self.domains)
                    if size is not None and int(size)>0 and len(data)!=int(size):raise ValueError("Attachment length mismatch")
                    relative,created=await asyncio.to_thread(save_received,root,file_id,name,data,self.maximum)
                    self.lookup[key]=relative
                    while len(self.lookup)>256:self.lookup.popitem(last=False)
                if not created:continue
                # Give the model a path to read on demand. Do not execute content
                # or simulate a user command. Existing text-file cache can use it.
                chain=event.message_obj.message
                if notice:
                    chain.append(File(name=name,file=str(root/relative)))
                else:
                    for part in chain:
                        if isinstance(part,File) and getattr(part,"name",None)==name:
                            part.url=None
                            part.file_=str(root/relative)
                chain.append(Plain(f"[附件已保存到本会话工作区: {relative}，{len(data)} 字节]"))
                event.message_str=(event.message_str or "")+f" [附件: {relative}]"
                logger.info("LLBot attachment received: size=%s",len(data))
            except (asyncio.CancelledError,KeyboardInterrupt):
                raise
            except Exception as exc:
                # No signed URL, file contents, or paths in logs.
                logger.warning("LLBot attachment receive failed: %s",type(exc).__name__)
