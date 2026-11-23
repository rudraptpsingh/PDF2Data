"""Keep a finished package's large layout files gzipped at rest; unpacking restores the exact bytes.

No pipeline stage after the processed export reads these files. Audit and re-verification unpack first.
"""
import gzip,hashlib,io,json,os,tempfile
from pathlib import Path

PACKED=('layout.jsonl','extraction/presentation/layout.jsonl')
LEDGER='packed-files.json'


def _sha(raw):return hashlib.sha256(raw).hexdigest()


def _replace(path,raw):
    fd,temp=tempfile.mkstemp(dir=path.parent,prefix='.'+path.name+'.')
    try:
        with os.fdopen(fd,'wb') as out:out.write(raw)
        os.chmod(temp,0o644);os.replace(temp,path)
    except BaseException:
        Path(temp).unlink(missing_ok=True);raise


def _gzip(raw):
    out=io.BytesIO()
    with gzip.GzipFile(filename='',mode='wb',compresslevel=6,fileobj=out,mtime=0) as f:f.write(raw)
    return out.getvalue()


def is_packed(folder):return (Path(folder)/LEDGER).exists()


def pack_package(folder):
    """Gzip the layout files. The ledger is written before any original is removed, so a stop loses nothing."""
    folder=Path(folder)
    if is_packed(folder):  # finish a pack that stopped after its ledger was written
        for name in json.loads((folder/LEDGER).read_text())['files']:
            path=folder/name
            if path.with_name(path.name+'.gz').is_file():path.unlink(missing_ok=True)
        return {'files':0,'bytes_before':0,'bytes_after':0}
    artifacts=json.loads((folder/'l1-package.json').read_text()).get('artifacts',{});files={};before=after=0
    for name in PACKED:
        path=folder/name
        if not path.is_file():continue
        raw=path.read_bytes();sha=_sha(raw)
        if name in artifacts and artifacts[name]!=sha:raise ValueError(f'package file differs from its receipt: {name}')
        packed=_gzip(raw)
        if gzip.decompress(packed)!=raw:raise ValueError(f'gzip round trip differs: {name}')
        _replace(path.with_name(path.name+'.gz'),packed)
        files[name]={'sha256':sha,'bytes':len(raw)};before+=len(raw);after+=len(packed)
    _replace(folder/LEDGER,(json.dumps({'schema_version':'pdf2data.packed-files.v1','files':files},sort_keys=True)+'\n').encode())
    for name in files:(folder/name).unlink()
    return {'files':len(files),'bytes_before':before,'bytes_after':after}


def unpack_package(folder):
    """Restore the exact original bytes and remove the packed copies."""
    folder=Path(folder);ledger=folder/LEDGER
    if not ledger.exists():return {'files':0}
    files=json.loads(ledger.read_text())['files']
    for name,item in files.items():
        path=folder/name;packed=path.with_name(path.name+'.gz')
        if path.is_file() and _sha(path.read_bytes())==item['sha256']:continue
        raw=gzip.decompress(packed.read_bytes())
        if _sha(raw)!=item['sha256']:raise ValueError(f'packed file differs from its ledger: {name}')
        _replace(path,raw)
    for name in files:
        path=folder/name;path.with_name(path.name+'.gz').unlink(missing_ok=True)
    ledger.unlink()
    return {'files':len(files)}


def _folders(packages):
    packages=Path(packages)
    return sorted(p for p in packages.iterdir() if (p/'l1-package.json').exists())


def pack_packages(packages):
    done=[pack_package(p) for p in _folders(packages)]
    return {'packages':len(done),'bytes_before':sum(d['bytes_before'] for d in done),'bytes_after':sum(d['bytes_after'] for d in done)}


def unpack_packages(packages):
    done=[unpack_package(p) for p in _folders(packages)]
    return {'packages':len(done),'files':sum(d['files'] for d in done)}
