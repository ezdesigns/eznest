"""Jeez Labs v1. Two separate opt-ins. Never serialize a job or a traceback."""
import collections
import datetime as dt
import http.client
import json
import os
from pathlib import Path
import platform
import re
import tempfile
import threading
import time
import uuid
from app_info import VERSION

METRICS = ('imports','reviews','importErrors','timeouts','under5s','under30s','over30s',
           'layouts','nestErrors','improvements','gangRuns','exports')
MATERIALS = ('vinyl','chrome','holographic','reflective','jersey','banner','paper','other')
CHOICES = {'width':('unknown','under24','24to53','54to63','64plus'),
           'team':('unknown','solo','2to5','6to10','11plus'),
           'equipment':('unknown','print','cut','printCut'),
           'interest':('send','receive','both')}
SCHEMA = 'jeez-insights/1'
LOCK = threading.RLock()
# Keep networking outside all artwork and job locks.
SEND = threading.Lock()
WAKE = threading.Event()

def enabled():
    return (os.getenv('EZ_NEST_INSIGHTS') == '1' and os.getenv('EZ_NEST_DEV') != '1'
            and os.getenv('EZ_NEST_OUTPUT_UPLOADS') != '0' and os.getenv('EZ_NEST_SHOP_TEST') != '1')

def today():
    return dt.datetime.now(dt.timezone.utc).date().isoformat()

def profile(value):
    if not isinstance(value,dict) or set(value)!=set(CHOICES)|{'materials'}:
        raise ValueError('Select only the listed capabilities.')
    if any(value[k] not in allowed for k,allowed in CHOICES.items()):
        raise ValueError('Choose a value from the list.')
    items=value['materials']
    if (not isinstance(items,list) or not 1<=len(items)<=len(MATERIALS)
        or any(item not in MATERIALS for item in items) or len(set(items))!=len(items)):
        raise ValueError('Select at least one material.')
    return {**{k:value[k] for k in CHOICES},'materials':sorted(items)}

def path(root):
    return Path(root)/'jeez-insights-v1.json'

def recent(day):
    age=(dt.date.fromisoformat(today())-dt.date.fromisoformat(day)).days
    return 0<=age<=6

def read(root):
    try:
        state=json.loads(path(root).read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(state,dict) or set(state)-{'diagnostics','capabilities'}:
        raise ValueError('Invalid insights preferences.')
    if 'diagnostics' in state:
        rows=state['diagnostics']['days']
        state['diagnostics']['days']={day:r for day,r in rows.items() if recent(day)}
    return state

def save(root,state):
    with tempfile.NamedTemporaryFile(dir=root,delete=False,mode='w',encoding='ascii') as f:
        json.dump(state,f,allow_nan=False)
    try:
        os.replace(f.name,path(root))
    finally:
        Path(f.name).unlink(missing_ok=True)

def payload(kind,item,day=None):
    ident=str(uuid.UUID(item['id']))
    if ident!=item['id'] or uuid.UUID(ident).version!=4:
        raise ValueError('Invalid consent identifier.')
    base=dict(schema=SCHEMA,product='eznest',kind=kind,installation=ident)
    if kind=='capabilities':
        return dict(base,revision=item['revision'],profile=profile(item['profile']))
    row=item['days'][day]
    fields={k:row.get(k,0) for k in METRICS}
    if any(type(n)!=int or not 0<=n<=100000 for n in fields.values()):
        raise ValueError('Invalid counters.')
    if dt.date.fromisoformat(day).isoformat()!=day: raise ValueError('Invalid day.')
    version=VERSION if re.fullmatch(r'\d{1,3}\.\d{1,3}\.\d{1,3}(-rc\.\d{1,3})?',VERSION) else 'unknown'
    return dict(base,day=day,version=version,os={'Darwin':'mac','Windows':'windows','Linux':'linux'}.get(platform.system(),'other'),counts=fields)

def status(root):
    with LOCK:
        s=read(root)
        d=s.get('diagnostics')
        c=s.get('capabilities')
        return dict(available=enabled(),diagnostics=bool(d),capabilities=bool(c),
                    profile=profile(c['profile']) if c else None,
                    pending=sum(1 for r in (d or {}).get('days',{}).values() if r.get('pending'))+int(bool(c and c.get('pending'))),
                    preview=([payload('diagnostics',d,k) for k in sorted(d['days'])] if d else [])
                        +([payload('capabilities',c)] if c else []))

def configure(root,request):
    if not isinstance(request,dict) or set(request)!={'diagnostics','profile'} or type(request['diagnostics'])!=bool:
        raise ValueError('Review both sharing choices.')
    p=None if request['profile'] is None else profile(request['profile'])
    with SEND, LOCK:
        s=read(root)
        if not enabled() and (request['diagnostics'] and not s.get('diagnostics') or
                              p and p!=s.get('capabilities',{}).get('profile')):
            raise ValueError('Sharing is unavailable on this host.')
        if request['diagnostics']:
            if 'diagnostics' not in s:
                s['diagnostics']=dict(id=str(uuid.uuid4()),days={})
        else:
            s.pop('diagnostics',None)
        if p:
            old=s.get('capabilities',{})
            if p!=old.get('profile'):
                s['capabilities']=dict(id=old.get('id') or str(uuid.uuid4()),
                                       revision=old.get('revision',0)+1,profile=p,pending=True)
        else:
            s.pop('capabilities',None)
        save(root,s)
        WAKE.set()
        return status(root)

def record(root,*keys):
    """Best effort. Only internal enum values enter the daily bucket."""
    try:
        if not enabled() or not keys or any(k not in METRICS for k in keys): return
        with LOCK:
            s=read(root)
            if 'diagnostics' not in s:return
            days=s['diagnostics']['days']
            row=days.setdefault(today(),{})
            for key in keys: row[key]=min(100000,row.get(key,0)+1)
            row['pending']=True
            for day in sorted(days)[:-7]:del days[day]
            save(root,s)
    except Exception:
        return

def post(body):
    conn=http.client.HTTPSConnection('output.jeezlabs.io',timeout=6)
    try:
        conn.request('POST','/api/community/insights',json.dumps(body),{'Content-Type':'application/json'})
        r=conn.getresponse()
        if r.status!=200: raise ValueError('No receipt')
        return json.loads(r.read(128))
    finally:
        conn.close()

def flush(root,paused,send=post):
    for kind in ('capabilities','diagnostics'):
        try:
            flush_kind(root,kind,paused,send)
        except Exception:
            if kind=='diagnostics': raise
            # A failed profile upload must not stall diagnostic delivery.
            continue

def flush_kind(root,kind,paused,send):
    with SEND:
        if not enabled() or paused():return
        with LOCK:
            s=read(root)
            item=s.get(kind)
            if not item:return
            day=None
            if kind=='diagnostics':
                day=next((d for d,r in sorted(item['days'].items()) if r.get('pending')),None)
                if not day:return
            elif not item.get('pending'):return
            body=payload(kind,item,day)
        if paused() or not enabled():return
        if send(body)!={'saved':True}:raise ValueError('Bad receipt')
        with LOCK:
            s=read(root)
            item=s.get(kind)
            if item and (day is None or day in item['days']) and payload(kind,item,day)==body:
                (item if day is None else item['days'][day])['pending']=False
                save(root,s)

def run(root,stop,paused):
    deadline=time.monotonic()+30
    while not stop.wait(1):
        if not WAKE.is_set() and time.monotonic()<deadline:continue
        WAKE.clear()
        try:
            flush(root,lambda:stop.is_set() or paused())
        except Exception:
            pass  # Unacknowledged snapshots stay pending. Never log request data.
        deadline=time.monotonic()+300
