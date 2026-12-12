import sys
import json
import threading
import http.client
from unittest.mock import patch
from http.server import ThreadingHTTPServer

import pytest
from agent_runner import AgentError
from mindcore import Cli, PortableMigration
from mindcore_mcp import Jobs
from console_app import forecast, Console, handler
from session_flow import SessionFlow
import test_cursor_history


def test_fixed_cycle():
    now = 10 * 86400
    sample = dict(total=100, used=55, days=7, reset=now+4*86400, updated=now)
    p = forecast(sample, now)
    assert round(p['expected'], 2) == 42.86 and round(p['difference'], 2) == 12.14
    assert p['daily'] == 11.25 and round((p['exhausted'] - now)/86400, 2) == 2.45
    assert forecast(sample, now + 5*86400)['exhausted'] is None
    assert forecast({**sample, 'used': 0}, now)['exhausted'] is None
    with pytest.raises(ValueError):
        forecast({**sample, 'total': float('inf')}, now)


def test_tasks_are_linked_and_concurrency_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setenv('MINDCORE_MAX_JOBS','4')
    store = Jobs(tmp_path/'jobs.db')
    def create(idx, **attrs):
        return store.create(dict(cwd=str(tmp_path/str(idx)),caller='master',agent='dsh', **attrs))[0]
    root = create(1)
    with pytest.raises(AgentError):
        create(1)
    sub = create(2,parent_job_id=root)
    third = create(3,parent_job_id=sub)
    assert store.snapshot(third)['root_job_id']==root
    assert store.snapshot(third)['parent_job_id']==sub
    create(4)
    with pytest.raises(AgentError):
        create(5)


def test_local_console_boundary(tmp_path):
    view=Console(Jobs(tmp_path/'test.db'),tmp_path,tmp_path/'history')
    with pytest.raises(ValueError):
        view.command('return', {'name':'../escape'})
    with ThreadingHTTPServer(('127.0.0.1',0),handler(view)) as server:
        worker=threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
            for method,path,headers,status in [
                    ('GET','/',{},200),('GET','/',{'Host':'other.host'},403),
                    ('GET','/state',{},403),('POST','/transfer',{'Origin':'http://untrusted.local'},403)]:
                conn.request(method,path,headers=headers)
                response=conn.getresponse()
                assert response.status==status
                response.read()
            conn.close()
        finally:
            server.shutdown()
            worker.join()


def test_grok_ide_to_agydesktop_and_roots(tmp_path):
    home,db,cid,*_ = test_cursor_history.CursorHistoryTests().fixture(tmp_path)
    before=db.read_bytes()
    project=tmp_path/'app'
    project.mkdir()
    library=tmp_path/'lib'
    library.mkdir()
    args=['mindcore.py','transfer','--from','grok-ide','--source-home',str(home),'--session',cid,
          '--to','agy-desktop','--target-home',str(tmp_path/'agy'),'--backup-dir',str(tmp_path),
          '--project',str(project),'--root',str(library)]
    with patch.object(sys,'argv',args):
        assert Cli.main()==0
    receipt=next(tmp_path.glob('transfer-*/target.json'))
    data=json.loads(receipt.read_bytes())
    snapshot=SessionFlow.verify(receipt.parent/'source'/'session.json')
    assert snapshot['raw_file']=='native.zip' and snapshot['native_session_id']==cid
    assert str(library) in data['projectMapping']['unmounted'] and 'returnPoint' not in data
    assert db.read_bytes()==before
    rows=PortableMigration.target_history(data,{},30)
    assert [r['text'] for r in rows]==['synthetic prompt','synthetic answer']
