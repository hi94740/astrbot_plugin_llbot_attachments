"""Run with real AstrBot installed, fake bot/actions and temporary files only."""
import asyncio
import importlib
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from astrbot.api.message_components import File, Plain
from astrbot.api.event import MessageChain
from astrbot.core.platform.astr_message_event import current_message_event
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import AiocqhttpMessageEvent

async def run():
    module=importlib.import_module("astrbot_plugin_llbot_attachments.main")
    calls=[]
    class Bot:
        async def call_action(self, action, **kwargs):
            calls.append((action, kwargs))
            if action.startswith("get_"):return {"url":"https://ftn.qq.com/fixture"}
            return {"file_id":"fixture-id"}
    bot=Bot()
    adapter=SimpleNamespace(bot=bot)
    ctx=SimpleNamespace(get_platform_inst=lambda p:adapter if p=="example" else None)
    original=AiocqhttpMessageEvent.__dict__["send_message"]
    async def ordinary(cls,bot,chain,event=None,is_group=False,session_id=None):
        calls.append(("ordinary",list(chain.chain)))
    AiocqhttpMessageEvent.send_message=classmethod(ordinary)
    origin="example:GroupMessage:12345"
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp)/"example_GroupMessage_12345"
        root.mkdir()
        (root/"fixture.txt").write_bytes(b"abc")
        module.get_astrbot_workspaces_path=lambda:temp
        async def fetch(url,*args):
            assert url=="https://ftn.qq.com/fixture"
            return b"abc"
        module.download_bounded=fetch
        cfg={"enabled":True,"platform_id":"example","allowed_sessions":[origin]}
        plugin=module.AttachmentBridge(ctx,cfg)
        await plugin.initialize()
        try:
            cur=SimpleNamespace(unified_msg_origin=origin,get_self_id=lambda:"3456")
            token=current_message_event.set(cur)
            try:
                await AiocqhttpMessageEvent.send_message(bot,MessageChain(chain=[Plain("start"),File(name="fixture.txt",file="fixture.txt"),Plain("end")]),None,True,"12345")
                assert [c[0] for c in calls]==["ordinary","upload_group_file","ordinary"],calls
                assert calls[1][1]["file"]=="base64://YWJj"
                assert calls[1][1]["group_id"]==12345
                cur.unified_msg_origin="example:GroupMessage:999"
                try:await AiocqhttpMessageEvent.send_message(bot,MessageChain(chain=[File(name="fixture.txt",file="fixture.txt")]),None,True,"12345")
                except ValueError:pass
                else:raise AssertionError("cross-session accepted")
                assert len(calls)==3
            finally:current_message_event.reset(token)
            raw={"post_type":"notice","notice_type":"group_upload","self_id":3456,"group_id":12345,"user_id":6789,"file":{"id":"opaque-1","name":"received.txt","size":3}}
            incoming=SimpleNamespace(unified_msg_origin=origin, get_platform_name=lambda:"aiocqhttp", get_sender_id=lambda:"6789",get_self_id=lambda:"3456",bot=bot,message_obj=SimpleNamespace(raw_message=raw,message=[]),message_str="")
            await plugin.receive(incoming)
            assert len(incoming.message_obj.message)==2, incoming.message_obj.message
            assert isinstance(incoming.message_obj.message[0],File)
            assert len(list((root/"attachments").iterdir()))==1
            assert next((root/"attachments").iterdir()).read_bytes()==b"abc"
            await plugin.receive(incoming)
            assert len([x for x in calls if x[0]=="get_group_file_url"])==1
            # Real LLBot emits both a group_upload notice and a File message.
            # Real AstrBot uses Pydantic v1: its property setter for `file`
            # cannot be assigned as a model field; set `file_` instead.
            component=File(name="received.txt",url="https://ftn.qq.com/fixture")
            incoming.message_obj.raw_message={"post_type":"message","self_id":3456,"group_id":12345,"user_id":6789,"message":[{"type":"file","data":{"file_id":"opaque-1","file_name":"received.txt","file_size":3}}]}
            incoming.message_obj.message=[component]
            await plugin.receive(incoming)
            assert component.url is None and Path(component.file_).read_bytes()==b"abc"
            assert len([x for x in calls if x[0]=="get_group_file_url"])==1
            assert len(incoming.message_obj.message)==1
            # Also exercise a File message received before a notice.
            component2=File(name="another.txt",url="https://ftn.qq.com/fixture")
            incoming.message_obj.raw_message["message"][0]["data"].update(file_id="opaque-2",file_name="another.txt")
            incoming.message_obj.message=[component2]
            await plugin.receive(incoming)
            assert component2.url is None and Path(component2.file_).read_bytes()==b"abc"
            assert len(incoming.message_obj.message)==2
            assert len([x for x in calls if x[0]=="get_group_file_url"])==2
            print("Actual AstrBot API smoke: mixed chain order, same-session, cross-session denied, received File+metadata, deduplicated")
        finally:
            await plugin.terminate()
            assert AiocqhttpMessageEvent.__dict__["send_message"].__func__ is ordinary
            AiocqhttpMessageEvent.send_message=original

if __name__=="__main__":asyncio.run(run())
