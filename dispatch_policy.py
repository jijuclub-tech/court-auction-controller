"""Controller-local policy. All datetimes and service days are Korean time."""
import datetime as dt,json,re,time,sqlite3,hashlib
KST=dt.timezone(dt.timedelta(hours=9))
LG='collector-02'
VENDORS=('dooin','auction1','ggi')
def init(c):
 c.executescript("""
 CREATE TABLE IF NOT EXISTS control_permit(name TEXT PRIMARY KEY,until_s INTEGER,revision INTEGER,stopped INTEGER);
 CREATE TABLE IF NOT EXISTS policy_orders(work_key TEXT PRIMARY KEY,kind TEXT,source TEXT,target TEXT,body TEXT,status TEXT DEFAULT 'PENDING');
 CREATE TABLE IF NOT EXISTS policy_errors(event TEXT PRIMARY KEY,origin TEXT,case_key TEXT,region TEXT);
 CREATE TABLE IF NOT EXISTS control_audit(id INTEGER PRIMARY KEY, actor TEXT, action TEXT, target TEXT, at INTEGER);
 """)
def assign(region):
 if region.startswith(('대전','충남','충청남도','세종')):return 'ggi'
 if region.startswith('서울'):return 'auction1'
 if region.startswith(('부산','인천','대구','울산','광주','경기','강원','충북','충청북도','전북','전라북도','전남','전라남도','경북','경상북도','경남','경상남도','제주')):return 'dooin'
 raise ValueError('verified region required')
def order(c,kind,source,target,body):
 raw=json.dumps([kind,source,body],sort_keys=True,ensure_ascii=False)
 key=hashlib.sha256(raw.encode()).hexdigest()
 c.execute("INSERT OR IGNORE INTO policy_orders(work_key,kind,source,target,body) VALUES(?,?,?,?,?)",(key,kind,source,target,json.dumps(body,ensure_ascii=False,sort_keys=True)))
def daily(c,stamp):
 now=dt.datetime.fromtimestamp(stamp,KST);day=now.date()
 if now.hour>=7:order(c,'sale_results','court',None,{'date':str(day-dt.timedelta(days=1)),'fields':['price','bidders','unsold']})
 if now.hour>=12:
  for source in ('auction1','modu','yoittang'):order(c,'preliminary',source,LG,{'date':str(day)})
def failure(c,name,b):
 if b.get('source_id')!='court' or b.get('reason') not in ('missing','failed','unsold','long_hold'):raise ValueError('reason')
 region=b.get('region','');vendor=assign(region)
 data={k:b.get(k) for k in ('court_id','case_no','item_no')}
 if not isinstance(b.get('received',[]),list):raise ValueError('received')
 if not all(isinstance(v,str) and re.fullmatch(r,v) for v,r in zip(data.values(),('B[0-9]{6}','[0-9]{4}타경[0-9]+','[0-9]+'))):raise ValueError('case')
 key=json.dumps(data,sort_keys=True)
 c.execute('INSERT OR IGNORE INTO policy_errors VALUES(?,?,?,?)',(b['event_id'],name,key,region))
 if b['reason']=='failed' and c.execute('SELECT count(*) FROM policy_errors WHERE case_key=?',(key,)).fetchone()[0]<2:return
 for kind in ('registry','registry_summary','appraisal'):
  if kind in b.get('received',[]):continue
  if c.execute("""SELECT 1 FROM central_jobs WHERE court_id=? AND case_no=? AND item_no=? AND doc_type=? AND status IN ('VERIFIED','REPORTED')""",tuple(data.values())+(kind,)).fetchone():continue
  order(c,kind,vendor,LG,data)
def policy(c,name,stamp=None):
 stamp=int(time.time()) if stamp is None else stamp
 daily(c,stamp)
 row=c.execute('SELECT until_s,revision,stopped FROM control_permit WHERE name=?',(name,)).fetchone()
 permitted=bool(row and not row[2] and row[0]>stamp)
 p=dict(version=1,revision=row[1] if row else 0,until=min(stamp+75,row[0]) if permitted else 0,enabled=permitted,
        endpoint='vendor' if name==LG else 'court',sale_hour_kst=7)
 if name==LG:
  hour=dt.datetime.fromtimestamp(stamp,KST).hour
  p.update(vendors=list(VENDORS),active_vendor=VENDORS[hour%3],daily_min_each=50,cycle_seconds=3600,pace='human_or_slower',speed_up=False)
 if permitted and name!=LG:
  p['due_sales']=[dict(x) for x in c.execute("SELECT work_key,body FROM policy_orders WHERE kind='sale_results' AND status='PENDING' ORDER BY rowid LIMIT 7")]
 if permitted:
  rows=c.execute("""SELECT work_key,kind,source,body FROM policy_orders WHERE status='PENDING'
    AND target=? AND source=? ORDER BY rowid LIMIT 20""",(name,p.get('active_vendor'))).fetchall()
  p['orders']=[dict(x) for x in rows]
 return p
def permit(c,target,action,seconds,actor,stamp):
 if action not in ('START','STOP','EMERGENCY_STOP','RESUME','PAUSE'):raise ValueError('unsupported')
 if not 1<=seconds<=3600:raise ValueError('ttl')
 with c:
  rows=c.execute("SELECT name FROM collectors WHERE status='approved' AND type='control' AND token_hash<>''").fetchall()
  names=[x[0] for x in rows if target in ('ALL',x[0]) or target=='EXTERNAL' and re.fullmatch('collector-0[3-7]',x[0])]
  if not names:raise ValueError('invalid target')
  for n in names:
   old=c.execute('SELECT stopped FROM control_permit WHERE name=?',(n,)).fetchone()
   if old and old[0]==2 and action in ('RESUME','PAUSE','STOP'):raise ValueError('emergency requires explicit START')
   stopped=2 if action=='EMERGENCY_STOP' else int(action in ('STOP','PAUSE'))
   c.execute("""INSERT INTO control_permit VALUES(?,?,1,?) ON CONFLICT(name) DO UPDATE SET until_s=excluded.until_s,
    revision=control_permit.revision+1,stopped=excluded.stopped""",(n,stamp+seconds if not stopped else 0,stopped))
   c.execute('INSERT INTO control_audit(actor,action,target,at) VALUES(?,?,?,?)',(actor,action,n,stamp))
 return names
