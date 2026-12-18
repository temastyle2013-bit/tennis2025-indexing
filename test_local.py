import os,subprocess as sp,tempfile,json
from pathlib import Path
import render_index as m
with tempfile.TemporaryDirectory() as d:
 p=Path(d)
 def git(*args):
    return sp.check_output(['git',*args],cwd=d,stderr=sp.DEVNULL)
 git('init','-b','main')
 for f in m.FILES[:2]: (p/f).write_text('{}')
 git('add','.')
 git('-c','user.name=test','-c','user.email=test@example.com','commit','-m','init')
 git('checkout','-b','other')
 original=sp.run
 def fake(cmd,**kw):
    if cmd[:2]==['git','clone']:cmd[-2]=d
    return original(cmd,**kw)
 sp.run=fake
 m.ENV=dict(os.environ,INDEXING_GIT_TOKEN='mock',YANDEX_OAUTH_TOKEN='mock')
 m.token=lambda:'mock'
 m.scripts=lambda:['open("indexing_state.json","w").write(\'{"pages":{"test":1}}\'); print("Errors: 0")','print("Errors: 1")']
 url='https://tennis2025.ru/test'
 assert not m.run(url)
 assert json.loads(git('show','main:render_pending.json'))[url]=='retry'
 m.scripts=lambda:['assert "test" in open("indexing_state.json").read(); print("Errors: 0")','print("Errors: 0")']
 assert m.run(url)
 assert json.loads(git('show','main:render_pending.json'))=={}
 import threading
 signal=threading.Event()
 m.scripts=lambda:['print("Errors: 0")','print("Errors: 1")']
 assert not m.run(url,signal) and signal.is_set()
 assert json.loads(git('show','main:render_pending.json'))[url]==[1]
 m.scripts=lambda:['raise AssertionError("Google repeated")','print("Errors: 0")']
 assert m.run(url,signal,retry=True)
 assert not json.loads(git('show','main:render_pending.json'))
