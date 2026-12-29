import asyncio
import base64
import os
import tempfile
import unittest
from pathlib import Path
from bridge import session_parts, workspace, read_workspace, send_file, save_received, approved_url, safe_name

class FakeBot:
    def __init__(self, response=None, error=None):
        self.calls=[]
        self.response={"file_id":"test-only"} if response is None else response
        self.error=error
    async def call_action(self, action, **kwargs):
        self.calls.append((action,kwargs))
        if self.error:raise self.error
        return self.response

class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory()
        self.base=Path(self.t.name)
        self.origin="example:GroupMessage:12345"
        self.root=workspace(self.base,self.origin)
        self.root.mkdir()
        (self.root/"fixture.txt").write_bytes(b"harmless test\n")
    def tearDown(self):self.t.cleanup()

    async def test_group(self):
        bot=FakeBot()
        r=await send_file(bot,self.root,self.origin,"fixture.txt","",100,34)
        self.assertEqual(r["size"],14)
        a,p=bot.calls[0]
        self.assertEqual(a,"upload_group_file")
        self.assertEqual(p["group_id"],12345)
        self.assertEqual(p["self_id"],34)
        self.assertEqual(base64.b64decode(p["file"][9:]),b"harmless test\n")
    async def test_private(self):
        bot=FakeBot()
        await send_file(bot,self.root,"example:FriendMessage:6789",str(self.root/"fixture.txt"),"x.txt",100,34)
        self.assertEqual(bot.calls[0][0],"upload_private_file")
        self.assertEqual(bot.calls[0][1]["user_id"],6789)
    async def test_rejection_no_retry(self):
        bot=FakeBot(error=ValueError("sensitive raw response"))
        with self.assertRaisesRegex(RuntimeError,"outcome uncertain") as ctx:
            await send_file(bot,self.root,self.origin,"fixture.txt","",100,34)
        self.assertNotIn("sensitive",str(ctx.exception))
        self.assertEqual(len(bot.calls),1)
    async def test_missing_id(self):
        bot=FakeBot(response={})
        with self.assertRaises(RuntimeError):
            await send_file(bot,self.root,self.origin,"fixture.txt","",100,34)
        self.assertEqual(len(bot.calls),1)
    def test_limits(self):
        with self.assertRaises(ValueError):read_workspace(self.root,"fixture.txt",1)
        with self.assertRaises(ValueError):read_workspace(self.root,"https://qq.com/file",100)
        with self.assertRaises(ValueError):read_workspace(self.root,"../other",100)
        with self.assertRaises(ValueError):read_workspace(self.root,str(self.base/"other"),100)
        for x in ["../x","a/b","a\\b","\0","\n",".",".."]:
            with self.assertRaises(ValueError):safe_name(x)
    def test_symlink(self):
        outside=self.base/"outside"
        outside.write_bytes(b"x")
        (self.root/"link").symlink_to(outside)
        with self.assertRaises(OSError):read_workspace(self.root,"link",100)
        os.link(outside,self.root/"hard")
        with self.assertRaises(ValueError):read_workspace(self.root,"hard",100)
        (self.root/"dir").symlink_to(self.base)
        with self.assertRaises(OSError):read_workspace(self.root,"dir/outside",100)
    def test_receive_dedup(self):
        path,created=save_received(self.root,"file-1","demo.zip",b"data",100)
        self.assertTrue(created)
        self.assertEqual(read_workspace(self.root,path,100)[0],b"data")
        self.assertEqual(save_received(self.root,"file-1","demo.zip",b"data",100),(path,False))
        with self.assertRaises(ValueError):save_received(self.root,"file-1","demo.zip",b"other",100)
    def test_receive_symlink(self):
        (self.root/"attachments").symlink_to(self.base)
        with self.assertRaises(OSError):save_received(self.root,"id","test.txt",b"x",100)
    def test_url(self):
        self.assertEqual(approved_url("https://ftn.qq.com/file",("qq.com",)),"ftn.qq.com")
        for url in ["http://ftn.qq.com/file","https://qq.com.evil.com/file","https://qq.com@evil.com/","https://127.0.0.1/","https://qq.com:444/file"]:
            with self.assertRaises(ValueError):approved_url(url,("qq.com",))
    def test_session(self):
        with self.assertRaises(ValueError):workspace(self.base,"../:GroupMessage:12")
        with self.assertRaises(ValueError):session_parts("example:GroupMessage:123/4")
