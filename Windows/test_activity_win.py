"""Synthetic fixtures only, never inspect the actual desktop or browser data."""
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Backend"))
import activity_win as a
from test_m7_3_activity_and_browser import _create_mock_chrome_history


def verify():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        db = root / "data" / "memory.db"
        def call(op, **fields):
            return a.dispatch(db, {"op": op, **fields})

        cfg = call("state")["config"]
        assert not cfg["profiles"] and not any(cfg[x] for x in a.CHANNELS)
        payload = dict(kind="clipboard", source_app="notepad.exe", content="蓝鲸 项目甲")
        assert not a._record(db, "clipboard", 0, payload)["recorded"]
        cfg.update(allow=["notepad.exe"], exclude=["test.exe"], domains=["excluded.test"],
                   clipboard=True, windows=True, clipper=True)
        cfg = call("save", config=cfg)["config"]
        assert a._allowed("notepad.exe", cfg, True)
        assert not a._allowed("unknown.exe", cfg, True)
        assert not a._allowed("test.exe", dict(cfg,mode="blacklist"))
        assert a._allowed("other.exe", dict(cfg,mode="blacklist"))
        assert a._record(db, "clipboard", cfg["generation"], payload)["recorded"]
        assert not a._record(db, "clipboard", cfg["generation"], payload)["recorded"]
        with a.Receiver(db, port=0) as server:
            def clip(url):
                client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
                try:
                    client.request("POST", "/clip", body=json.dumps({"title":"示例","url":url, "content":"蓝鲸"}),
                        headers={"Content-Type":"application/json","Origin":"chrome-extension://"+"a"*32})
                    return json.loads(client.getresponse().read())
                finally:
                    client.close()
            assert not clip("https://excluded.test/")["recorded"]
            assert clip("https://example.org/")["recorded"]
            call("pause",paused=True)
            assert not clip("https://example.org/news")["recorded"]
            assert not a._record(db,"clipboard",cfg["generation"],dict(payload,content="暂停"))["recorded"]
            call("pause",paused=False)
            assert not a._record(db,"clipboard",cfg["generation"],dict(payload,content="过期"))["recorded"]

        assert call("note", text="蓝鲸样例", title="独立标题")["recorded"]
        filtered = call("sessions",kind="quick_note")
        assert filtered["total_items"] == 1
        note = filtered["sessions"][0]["items"][0]
        assert note["title"] == "独立标题"
        assert call("full",id=note["event_id"])["content"] == "蓝鲸样例"
        with patch.object(os,"startfile",create=True) as opener:
            target = call("list",kind="web_clip")["items"][0]
            call("open", id=target["event_id"])
            opener.assert_called_once_with("https://example.org/")
        assert call("list",query="蓝鲸")["total"]==3
        assert call("sessions")["total_items"]==3
        event = call("list",kind="quick_note")["items"][0]
        assert call("delete",id=event["event_id"])["deleted"]
        with patch.dict(os.environ,LOCALAPPDATA=str(root)):
            for browser, path in a.BROWSERS.items():
                file = root / path / "Default" / "History"
                file.parent.mkdir(parents=True)
                _create_mock_chrome_history(file,[(f"https://example.org/{browser}",browser,time.time()-10,2)])
            assert call("profiles")["profiles"]==["chrome:Default","edge:Default"]
            cfg.update(profiles=["edge:Default"])
            call("save",config=cfg)
            call("sync")
            call("sync")
            history=call("list",kind="browser_visit")
            assert history["total"]==1 and "edge" in history["items"][0]["url"]
            assert call("clear",confirm=True)["deleted_count"]==3
            assert not call("list")["items"]
        sample = dict(kind="window_focus",source_app="notepad.exe",title="窗口样本")
        event = a._record(db,"windows",cfg["generation"],sample)
        # Saving preferences invalidates outstanding samples.
        assert not event["recorded"]
        gen = call("state")["config"]["generation"]
        event = a._record(db,"windows",gen,sample)
        assert event["recorded"]
        a._duration(db,gen,event["event_id"],5)
        call("pause",paused=True)
        a._duration(db,gen,event["event_id"],10)
        assert call("list")["items"][0]["duration_sec"] == 5
    print("PASS Windows activity: opt-in, privacy, browser isolation, notes, clipper, workflow, pause and deletion")


if __name__=="__main__":
    verify()
