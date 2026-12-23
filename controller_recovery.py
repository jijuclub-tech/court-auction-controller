"""Controller #78. Run with python3 -I. No secrets in arguments or output."""
import argparse, hashlib, json, os, re, sqlite3, subprocess, tempfile, time
from pathlib import Path

DEVICE='collector-03'
CONF=Path('/etc/nginx/conf.d/bidguard-pico.conf')

def patch(text):
    lines=text.splitlines(True)
    starts=[i for i,line in enumerate(lines) if re.fullmatch(r'\s*location\s+\^~\s+/api/collector/files/\s*\{\s*',line)]
    if len(starts)!=1: raise ValueError('ambiguous upload location')
    depth=1
    spots=[]
    for i in range(starts[0]+1,len(lines)):
        line=lines[i].split('#',1)[0]
        if depth==1 and re.match(r'^\s*client_max_body_size\s+',line): spots.append(i)
        depth+=line.count('{')-line.count('}')
        if depth==0: break
    if depth or len(spots)!=1: raise ValueError('unexpected size directives')
    i=spots[0]
    if not re.fullmatch(r'\s*client_max_body_size\s+(1|64)[mM]\s*;\s*(?:#.*)?\s*',lines[i]):
        raise ValueError('unexpected limit')
    lines[i]=re.sub(r'\b1[mM]\b','64m',lines[i],count=1)
    return ''.join(lines)

def replace(path,data):
    st=path.stat()
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(data); f.flush(); os.fsync(f.fileno())
        os.fchown(f.fileno(),st.st_uid,st.st_gid); os.fchmod(f.fileno(),st.st_mode&0o777)
    os.replace(f.name,path)

def reload_nginx():
    subprocess.run(['/usr/sbin/nginx','-t'],check=True)
    subprocess.run(['/usr/bin/systemctl','reload','nginx'],check=True)

def apply():
    if CONF.is_symlink() or CONF.stat().st_uid!=0: raise ValueError('check nginx path')
    old=CONF.read_bytes()
    new=patch(old.decode()).encode()
    if new==old:
        print('already 64m'); return
    backup=Path(tempfile.mkdtemp(prefix='bidguard-nginx-',dir='/var/backups'))/CONF.name
    backup.write_bytes(old)
    print('backup',backup)
    if CONF.read_bytes()!=old: raise ValueError('concurrent edit')
    replace(CONF,new)
    try: reload_nginx()
    except BaseException:
        replace(CONF,old); reload_nginx(); raise
    print('64m configured, delivery still requires authenticated verification')

def audit(dbfile,receipt):
    data=json.loads(receipt.read_text(encoding='utf-8'))
    if data.get('device')!=DEVICE: raise ValueError('device mismatch')
    expected=data['ack']
    if not expected or not all(re.fullmatch('[a-f0-9]{64}',x) and type(n)==int and 0<n<=67108864 for x,n in expected.items()):
        raise ValueError('invalid ACK list')
    db=sqlite3.connect(dbfile.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        cols={r[1]:r[2].upper() for r in db.execute('pragma table_info(inbox)')}
        blobs=[k for k,v in cols.items() if v=='BLOB' and re.fullmatch('[a-zA-Z_0-9]+',k)]
        if len(blobs)!=1 or not {'device','sha256'}<=cols.keys():
            raise ValueError('unknown inbox schema; stop without claiming success: '+','.join(cols))
        verified=[]; failed=[]
        for digest,length in expected.items():
            cur=db.execute('select "'+blobs[0]+'" from inbox where device=? and sha256=? limit 2',(DEVICE,digest))
            a=cur.fetchone()
            ok=a and isinstance(a[0],bytes) and len(a[0])==length and a[0].startswith(b'%PDF-') and hashlib.sha256(a[0]).hexdigest()==digest and cur.fetchone() is None
            (verified if ok else failed).append(digest)
        return dict(device=DEVICE,verified=verified,failed=failed,checked=int(time.time()))
    finally: db.close()

def stage03(directory):
    import secrets
    directory.mkdir(mode=0o700)
    token=secrets.token_urlsafe(32)
    for name,content in [
        ('collector03.entry.json',json.dumps({DEVICE:token})),
        ('control_upload.env','BG_CONTROL_UPLOAD_URL=https://controller.jijuclub.com\nBG_CONTROL_COLLECTOR_NAME='+DEVICE+'\nBG_CONTROL_INGEST_TOKEN='+token+'\n')]:
        with os.fdopen(os.open(directory/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as f:
            f.write(content)
    print('Staged only. Merge entry into active relay token map, then securely deliver wallet to collector-03.')

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('action',choices=['plan','apply','audit','stage03'])
    p.add_argument('--db',type=Path); p.add_argument('--receipt',type=Path)
    p.add_argument('--private-dir',type=Path)
    a=p.parse_args()
    if a.action=='stage03':
        if not a.private_dir:p.error('new directory under a trusted private parent required')
        stage03(a.private_dir)
        raise SystemExit(0)
    if a.action=='plan': print('change needed:',patch(CONF.read_text())!=CONF.read_text())
    elif a.action=='apply': apply()
    else:
        if not a.db or not a.receipt:p.error('provide --db and --receipt')
        result=audit(a.db,a.receipt)
        print(json.dumps(result)); raise SystemExit(int(bool(result['failed'])))
