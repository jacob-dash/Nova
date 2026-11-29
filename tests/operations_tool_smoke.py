"""Run standalone: Nova tools remain callable without any dashboard mutation API."""
import asyncio
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from app import tools, toolkit
from app.research import _stores


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        ctx=SimpleNamespace(data_dir=Path(tmp),cfg={})
        async def run(name,args):
            assert tools.validate_args(name,args) is None
            return json.loads((await toolkit.registry[name].handler(args,ctx)).split('\n',1)[1])
        assert (await run('security_workbench',{'action':'base64_decode','text':'aGVsbG8='}))['result']=='hello'
        await run('risk_register',{'action':'finding','title':'Review dependencies','likelihood':4,'impact':4})
        assert (await run('risk_register',{'action':'summary'}))['high_risk']==1
        await run('canary_manage',{'action':'register','title':'Own file','url':'https://example.com/token'})
        assert len((await run('canary_manage',{'action':'list'}))['tokens'])==1
        _stores.pop(str(Path(tmp)/'research.db')).close()
        print('Nova tool registration, schemas and persistence passed independently of dashboard')


if __name__=='__main__':asyncio.run(main())
