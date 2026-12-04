"""Local evidence only: no network clients, trading imports or write operations."""
import base64, functools, importlib.util, json, math, os, re, selectors, signal, sqlite3, stat, subprocess, sys, time
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timedelta, time as clock
from zoneinfo import ZoneInfo

SECRET = re.compile(r"(password|passwd|passphrase|secret|credential|authorization|mnemonic|(?:seed|recovery|backup)[ _-]?(?:phrase|words)|api.?key|private.?key|access.?token|auth.?token|bot.?token|refresh.?token|system_prompt|model_config|origin_json)", re.I)
# Public identity fields are not credentials, even when written in upper case.
PUBLIC_FIELDS = frozenset(('tokenid', 'token_id', 'pool', 'poolid', 'pool_id', 'mint',
    'address', 'pubkey', 'public_key', 'solana_public_key', 'base_mint', 'quote_mint',
    'input_mint', 'output_mint', 'token_address', 'pool_address'))
SECRET_NAMES = frozenset(('key', 'token', 'auth', 'seed', 'private', 'bearer', 'rpc', 'url'))
ENV_SECRET = re.compile(r'KEY|TOKEN|AUTH|SECRET|PASS|MNEMONIC|SEED|PRIVATE|BEARER|RPC|URL')


def secret_name(name):
    return _secret_name(str(name))

@functools.lru_cache(maxsize=65536)
def _secret_name(name):
    # Pure function of the name; the collector asks it once per dict key, so the same few
    # hundred keys repeat hundreds of thousands of times per refresh.
    if name.lower() in PUBLIC_FIELDS:
        return False
    return (name.lower() in SECRET_NAMES or bool(SECRET.search(name))
            or (name.isupper() and bool(ENV_SECRET.search(name))))
# Owner policy: the dashboard reports this bot only, never a comparison with another bot.
# Keys are dropped on generic markers; an operator adds names through DASHBOARD_HIDE_KEYS
# (comma-separated, case-insensitive substrings), so no name has to live in this repository.
HIDE_MARKERS = ('comparison', 'reference_bot', 'other_bot', 'lp_comparison')
def hide_pattern(extra=None):
    raw = os.environ.get('DASHBOARD_HIDE_KEYS', '') if extra is None else extra
    words = [*HIDE_MARKERS, *(w.strip() for w in raw.split(',') if w.strip())]
    return re.compile('|'.join(re.escape(w) for w in words), re.I)
def own_only(value, pattern=None):
    """Drop, recursively, every key that names another bot or a comparison with one."""
    pattern = pattern or hide_pattern()
    if isinstance(value, dict): return {k: own_only(v, pattern) for k, v in value.items() if not pattern.search(str(k))}
    if isinstance(value, list): return [own_only(v, pattern) for v in value]
    return value
# Units this repository ships plus the Hermes gateway; DASHBOARD_EXTRA_UNITS adds an operator's own.
UNITS = ('azimuth.service','hermes-gateway.service','azimuth-sol-monitor.service','azimuth-sol-accounting.service','azimuth-sol-accounting.timer','azimuth-sol-rent.service','azimuth-sol-rent.timer')
UNIT_NAME = re.compile(r'^[A-Za-z0-9@_.-]{1,96}\.(service|timer)$')
def unit_list(extra=None):
    raw = os.environ.get('DASHBOARD_EXTRA_UNITS', '') if extra is None else extra
    more = [u.strip() for u in raw.split(',') if UNIT_NAME.match(u.strip()) and u.strip() not in UNITS]
    return [*UNITS, *dict.fromkeys(more)][:len(UNITS) + 16]
# RFC-style schemes have no fixed length limit; endpoint paths may contain credentials.
URL = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s\"'<>]+")
# Inspect every assignment/header name, so a public field before a secret cannot hide it.
ASSIGNMENT = re.compile(r"""(?<![\w.-])(["']?)([a-zA-Z_][a-zA-Z0-9_.-]*)\1[ \t]*[:=]""")
INLINE_CREDENTIAL = re.compile(r'(?i)\b(?:bearer[ \t]+|sk-)[A-Za-z0-9_.-]+.*$')
# Wallet phrases are often written as prose ("Seed phrase: ...", "mnemonic alpha bravo ..."), with no
# single-word name before a separator, so the words themselves mask the rest of the line.
# A bare word with nothing after it (a dictionary key such as "mnemonic") is left for the key check.
SECRET_PHRASE = re.compile(r'(?i)\b(mnemonic|(?:seed|recovery|backup|secret)[ _-]?(?:phrase|words))\b(.*)$')
MASKED = '[masked to end of line]'


def _mask_phrase(match):
    rest = match[2]
    if not rest.strip():
        return match[0]
    separator = '=' if rest.lstrip(' \t"\'').startswith((':', '=')) else ' '
    return match[1] + separator + MASKED


# Every masking rule needs one of these in the text: ':' or '=' (assignments, URLs), 'bearer' or
# 'sk-' (inline credentials), 'mnemonic' / 'phrase' / 'words' (wallet phrases). Under re.I a few
# non-ASCII letters fold onto ASCII ones (U+212A KELVIN SIGN matches 'k'), so only ASCII text may
# skip the rules; anything else takes the full path.
REDACT_TRIGGER = re.compile(r'[:=]|bearer|sk-|mnemonic|phrase|words', re.I)

def needs_redaction(value):
    return not value.isascii() or REDACT_TRIGGER.search(value) is not None

def redact_text(value):
    # Fast path: most strings are identifiers, symbols and numbers that no rule can touch.
    if not needs_redaction(value): return value
    return _redact_text(value)

def _redact_text(value):
    lines = []
    for line in value.splitlines(keepends=True):
        ending = line[len(line.rstrip('\r\n')):]
        # Prose wallet phrases first and unconditionally: text already carrying the mask sentinel is
        # untrusted input, so an earlier "[masked to end of line]" can never shield a later secret.
        line = SECRET_PHRASE.sub(_mask_phrase, line[:len(line) - len(ending)]) + ending
        for match in ASSIGNMENT.finditer(line):
            if secret_name(match[2]):
                line = line[:match.start()] + match[2] + '=' + MASKED + ending
                break
        line = URL.sub('[endpoint masked]', line)
        lines.append(INLINE_CREDENTIAL.sub(MASKED, line))
    return ''.join(lines)


def clean(value):
    if isinstance(value, dict):
        return {clean(str(k)): '[masked]' if secret_name(k) else clean(v) for k,v in value.items()}
    if isinstance(value, list): return [clean(v) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value,float) and not math.isfinite(value): return None
    return value

def scrub(value, pattern=None):
    """clean(own_only(value)) in one traversal: the collector's output is ~600k nodes, so the
    second walk was a third of a refresh. Same key filter, same masking, same output."""
    pattern = pattern or hide_pattern()
    # ~300k keys but only hundreds of distinct ones, and strings repeat (pools, mints, stages):
    # each distinct key/string is judged once per call. Key -> None (hidden) or (name, masked).
    keys = {}; texts = {}
    def key(k):
        name = str(k)
        if pattern.search(name): return None
        return redact_text(name), secret_name(k)
    def walk(v):
        t = type(v)
        if t is str:
            r = texts.get(v)
            if r is None: r = texts[v] = redact_text(v)
            return r
        if t is dict:
            out = {}
            for k, x in v.items():
                if type(k) is str:
                    kk = keys.get(k, keys)
                    if kk is keys: kk = keys[k] = key(k)
                else: kk = key(k)  # 1 == True == 1.0 share a dict slot; only str keys are cached
                if kk is not None: out[kk[0]] = '[masked]' if kk[1] else walk(x)
            return out
        if t is list: return [walk(x) for x in v]
        if t is int or t is bool or v is None: return v
        if t is float: return v if math.isfinite(v) else None
        return clean(own_only(v, pattern))  # subclasses and rare types: the reference path
    return walk(value)

def number(v):
    return type(v) in (int, float) and math.isfinite(v)

def lamports(v, signed=False):
    return type(v) is int and abs(v) <= 2**53-1 and (signed or v >= 0)

def identifier(v):
    return isinstance(v, str) and 0 < len(v) <= 200

def optional_sum(values):
    values=list(values)
    return sum(values) if all(number(v) for v in values) else None

def open_regular(path):
    fd=os.open(path,os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd); raise OSError('not a regular evidence file')
    return os.fdopen(fd,'rb')

def incomplete(meta):
    return (meta.get('status') != 'ok' or bool(meta.get('invalid_lines'))
            or bool(meta.get('partial_line')) or bool(meta.get('truncated')))

def bounded_run(argv, *, capture_output=True, text=True, timeout=5, cap=2*1024*1024):
    """Fixed argv, bounded combined stdout/stderr, kill/reap our own process group."""
    chunks=[bytearray(),bytearray()]; total=0; status='ok'; deadline=time.monotonic()+timeout
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as proc:
        try:
            with selectors.DefaultSelector() as poll:
                for i,stream in enumerate((proc.stdout,proc.stderr)):
                    os.set_blocking(stream.fileno(),False); poll.register(stream,selectors.EVENT_READ,i)
                while poll.get_map():
                    remaining=deadline-time.monotonic()
                    if remaining<=0: status='timeout'; break
                    for key,_ in poll.select(min(remaining,.1)):
                        data=os.read(key.fd,min(65536,cap-total+1))
                        if not data: poll.unregister(key.fileobj); continue
                        total+=len(data)
                        if total>cap: status='over_cap'; break
                        chunks[key.data].extend(data)
                    if status!='ok': break
                if status=='ok':
                    try: proc.wait(timeout=max(.001,deadline-time.monotonic()))
                    except subprocess.TimeoutExpired: status='timeout'
        finally:
            if proc.poll() is None or status!='ok':
                try: os.killpg(proc.pid,signal.SIGKILL)
                except ProcessLookupError: pass
            proc.wait()
    return SimpleNamespace(stdout=bytes(chunks[0]).decode('utf-8','replace'),
                           stderr=bytes(chunks[1]).decode('utf-8','replace'),returncode=proc.returncode,
                           capture_status=status,capture_bytes=total,byte_cap=cap)

def tail(path, limit=500, budget=2*1024*1024):
    meta = {'path': str(path), 'status': 'missing', 'truncated': False, 'invalid_lines': 0}
    rows = []
    try:
        # Regular files only: a FIFO or symlink is refused instead of blocking the collector.
        with open_regular(path) as f:
            stat=os.fstat(f.fileno()); offset=max(0,stat.st_size-budget); f.seek(offset)
            data=f.read(budget)
        meta.update(status='ok', modified_at=stat.st_mtime, bytes=stat.st_size, truncated=offset>0)
        if offset: data=data.partition(b'\n')[2]
        lines=data.splitlines()
        # Concurrent append can leave a partial final line. Never present it as evidence.
        if data and not data.endswith(b'\n'): lines=lines[:-1];meta['partial_line']=True
        for line in lines:
            try:
                row=json.loads(line)
                if isinstance(row,dict): rows.append(row)
                else: meta['invalid_lines']+=1
            except (ValueError,UnicodeDecodeError): meta['invalid_lines']+=1
        meta['truncated'] |= len(rows)>limit
        rows=rows[-limit:]
    except FileNotFoundError: pass
    except OSError: meta['status']='unavailable'; meta['error']='not a readable regular file'
    meta['rows']=len(rows)
    return rows,meta

def event_time(row):
    return next((row[k] for k in ('ts','block_time','observed_at','closed_at','deployed_at','created_at','fetched_at') if number(row.get(k))),0)

def select(d, keys): return {k:d.get(k) for k in keys.split()}

def read_regular(path, cap):
    with open_regular(path) as f: data=f.read(cap+1)
    if len(data)>cap: raise ValueError('file exceeds its read cap')
    return data

def read_json(path):
    return json.loads(read_regular(path, 32*1024*1024))

# Day buckets follow the viewer's IANA zone (validated by the Go server); timestamps stay UTC epochs.
def zone(tz): return ZoneInfo(tz or 'UTC')
def local_day(ts, z): return datetime.fromtimestamp(ts, z).date()
def day_start(d, z): return datetime.combine(d, clock(0), z).timestamp()
NAV_LINE_BYTES=1024*1024
NAV_LOOKUP_BYTES=8*1024*1024
NAV_LOOKUP_READS=256
NAV_FULL_SCAN_BYTES=4*1024*1024

class NavBudget(Exception):
    pass

def _nav_line(f, offset, size, meta, deadline):
    """Validated complete JSON row; every alignment/drain read shares one budget."""
    def line():
        if time.monotonic() >= deadline or meta['read_calls'] >= NAV_LOOKUP_READS:
            raise NavBudget('work_cap')
        remaining=NAV_LOOKUP_BYTES-meta['read_bytes']
        if remaining <= 0: raise NavBudget('byte_cap')
        raw=f.readline(min(NAV_LINE_BYTES+1,remaining))
        meta['read_calls']+=1; meta['read_bytes']+=len(raw)
        if len(raw)>NAV_LINE_BYTES: raise NavBudget('line_cap')
        return raw
    if offset:
        f.seek(offset-1)
        if meta['read_calls']>=NAV_LOOKUP_READS or meta['read_bytes']>=NAV_LOOKUP_BYTES: raise NavBudget('work_cap')
        meta['read_calls']+=1; meta['read_bytes']+=1
        if f.read(1)!=b'\n':
            raw=line()
            if raw and not raw.endswith(b'\n'): raise NavBudget('partial_or_oversized_line')
    else: f.seek(0)
    while f.tell()<size:
        start=f.tell(); raw=line()
        if not raw.endswith(b'\n'):
            meta['partial_line']=True; return None
        try:
            row=json.loads(raw)
            if not isinstance(row,dict) or not number(row.get('ts')): raise ValueError('timestamp')
        except (ValueError,UnicodeDecodeError):
            meta['invalid_lines']+=1; continue
        return start,f.tell(),row['ts'],row
    return None

def nav_at(path, t, need=(), tries=50, meta=None):
    """Latest row, including unknown monetary fields. Optional need is explicit.

    Small files are fully validated. Large-file seeks are bounded; every row the
    lookup reads (binary search, backward scan, neighbour) is ordering-checked and
    any observed inversion marks the lookup partial. Ordering of unread rows is
    assumed (`visited_window_monotonic`), never proved.
    Never use an unparsed or nested timestamp to steer the search.
    """
    meta={} if meta is None else meta
    meta.update(status='missing',invalid_lines=0,read_calls=0,read_bytes=0,ordering_verified=False)
    if not number(t): meta['status']='invalid_cutoff'; return None
    deadline=time.monotonic()+2
    try:
        with open_regular(path) as f:
            info=os.fstat(f.fileno()); size=info.st_size
            if not stat.S_ISREG(info.st_mode): meta['status']='not_regular'; return None
            meta.update(status='ok',bytes=size)
            if size<=NAV_FULL_SCAN_BYTES:
                latest=None; previous=None
                while f.tell()<size:
                    found=_nav_line(f,f.tell(),size,meta,deadline)
                    if found is None: break
                    _,_,stamp,row=found
                    if previous is not None and stamp<previous: meta['out_of_order']=True
                    previous=stamp
                    if stamp<=t and all(number(row.get(k)) for k in need):
                        if latest is None or stamp>=latest['ts']: latest=row
                meta['ordering_verified']=not meta.get('out_of_order',False)
                if incomplete(meta) or meta.get('out_of_order'): meta['status']='partial'
                return latest
            # Whole-file ordering cannot be proved within the bounds; check it where we looked.
            # Every row read (offset, ts), including each row of the backward scan and one
            # neighbour line on each side of the pick, must be non-decreasing; any observed
            # inversion marks the lookup partial.
            meta.update(ordering_assumption='visited_window_monotonic')
            visited={}
            def seen(item):
                if item is not None: visited[item[0]]=item[2]
                return item
            def previous(start):
                back=65536
                while back<=4*NAV_LINE_BYTES:
                    cursor=max(0,start-back); last=None
                    while True:
                        # Every row read here is part of the ordering check, including the one
                        # that stops the scan: an inversion we read must not pass as ok.
                        item=seen(_nav_line(f,cursor,size,meta,deadline))
                        if item is None or item[0]>=start: break
                        last=item; cursor=item[1]
                    if last is not None or cursor==0: return last
                    back*=4
                return None
            def ordered():
                stamps=[visited[k] for k in sorted(visited)]
                return all(a<=b for a,b in zip(stamps,stamps[1:]))
            limit=size
            for _ in range(tries):
                first=seen(_nav_line(f,0,size,meta,deadline))
                if not first or first[0]>=limit or first[2]>t: return None
                best,lo,hi=first,first[1],limit
                while lo<hi:
                    mid=(lo+hi)//2; item=seen(_nav_line(f,mid,size,meta,deadline))
                    if item is None or item[0]>=limit or item[2]>t: hi=mid
                    else: best,lo=item,item[1]
                row=best[3]
                if number(row.get('ts')) and row['ts']<=t and all(number(row.get(k)) for k in need):
                    previous(best[0]); seen(_nav_line(f,best[1],size,meta,deadline))
                    meta['visited_rows']=len(visited)
                    if not ordered(): meta.update(status='partial',out_of_order=True)
                    return row
                limit=best[0]
            meta['status']='work_cap'
    except NavBudget as e: meta['status']=str(e)
    except FileNotFoundError: meta['status']='missing'
    except OSError: meta['status']='unavailable'
    return None

# Six weeks of local days for the dashboard's calendar; the NAV bridge keeps its 14-day window.
CALENDAR_DAYS=41

CASH_PARTS=('native_sol','lp_mark_sol','refundable_rent_sol')

def north_star(memory, now, days=14, tz='UTC', first=None, last=None, fallback=False):
    """Per local day in `tz`: the day's last snapshot. cash = native + LP mark + refundable rent;
    known = native + SPL mark + LP mark + rent. Unmeasured parts stay null, never 0.
    first/last (local dates) replace the trailing `days` window. With fallback, a day whose last
    snapshot has an unmeasured cash part takes cash from that day's last measured snapshot
    (bounded lookup) and is flagged cash_fallback; the source of the day stays the last row's."""
    path=memory/'dlmm_nav.jsonl'; out=[]; prev=None; z=zone(tz)
    today=local_day(now,z)
    first=today-timedelta(days=days) if first is None else first
    last=today if last is None else min(last,today)
    for back in range((last-first).days,-1,-1):
        day=last-timedelta(days=back); end=day_start(day+timedelta(days=1),z)
        source={}; row=nav_at(path,min(end-1,now),meta=source)
        if row is None or local_day(row['ts'],z)!=day:
            out.append({'day':day.isoformat(),'status':'no_snapshot' if not incomplete(source) else 'unknown','source':source}); prev=None; continue
        parts=[row.get(k) for k in CASH_PARTS]
        cash=optional_sum(parts); cash_ts=None
        if cash is None and fallback and not incomplete(source):
            fb=nav_at(path,row['ts'],need=CASH_PARTS,tries=8,meta={})
            if fb is not None and local_day(fb['ts'],z)==day:
                cash=optional_sum(fb.get(k) for k in CASH_PARTS); cash_ts=fb['ts']
        known=row.get('known_asset_subtotal_sol') if number(row.get('known_asset_subtotal_sol')) else None
        tokens=row.get('tokens') if isinstance(row.get('tokens'),list) else []
        item={'day':day.isoformat(),'status':'partial_day' if day==today else 'ok',
              'ts':row['ts'],'source':source,'native_sol':row.get('native_sol'),'cash_sol':cash,'known_sol':known,
              'lp_mark_sol':row.get('lp_mark_sol'),'spl_mark_sol':row.get('spl_mark_sol'),
              'refundable_rent_sol':row.get('refundable_rent_sol'),'wallet_history_complete':row.get('wallet_history_complete'),
              'unpriced_tokens':sum(1 for i in row.get('issues') or [] if isinstance(i,str) and i.startswith('unpriced_token:')),
              'quote_deferred_tokens':sum(1 for x in tokens if isinstance(x,dict) and x.get('mark_error')=='quote_budget_deferred'),
              'external_flow_lamports':row.get('external_flow_lamports')}
        if cash_ts is not None: item.update(cash_fallback=True,cash_ts=cash_ts)
        if incomplete(source): item['status']='partial_source'
        if prev and not incomplete(source) and not incomplete(prev['source']):
            item['d_cash_sol']=None if cash is None or prev['cash_sol'] is None else cash-prev['cash_sol']
            item['d_known_sol']=None if known is None or prev['known_sol'] is None else known-prev['known_sol']
            a,b=prev.get('external_flow_lamports'),item['external_flow_lamports']
            item['d_external_sol']=(b-a)/1e9 if lamports(a,True) and lamports(b,True) else None
            # Trading change: Δcash with deposits/withdrawals taken out. Unmeasured flows leave it unmeasured.
            dc,dx=item['d_cash_sol'],item['d_external_sol']
            item['d_trading_sol']=None if dc is None or dx is None else dc-dx
        out.append(item); prev=item
    return {'tz':tz,'days':out,'status':'partial' if any(incomplete(r['source']) for r in out) else 'ok','basis':'Last snapshot per local day in the viewer time zone, including unknown values. known = native + SPL mark + LP mark + refundable rent. cash = native + LP mark + refundable rent (no SPL marks). Deltas require consecutive days and complete source selection. Large files are searched within fixed read bounds; ordering is checked on every row a lookup reads (binary search, backward scan and one neighbour line on each side of the pick), and only an observed inversion marks a day partial.',
            'caveats':['SPL marks drop out when a quote is deferred or a token is unpriced: known then falls without a trade (phantom loss). cash excludes SPL marks and is immune to that, but also misses real token value.',
                       'External deposits/withdrawals are not netted out of either delta; check d_external_sol before reading a jump as profit.',
                       'Refundable rent is a recoverable reserve, not income; native growth can be recovered principal or rent.']}

MONTH_KEY=re.compile(r'^(\d{4})-(0[1-9]|1[0-2])$')

def nav_first_ts(path):
    """ts of the journal's first parseable row (one bounded forward read), or None."""
    meta={'invalid_lines':0,'read_calls':0,'read_bytes':0}
    try:
        with open_regular(path) as f:
            found=_nav_line(f,0,os.fstat(f.fileno()).st_size,meta,time.monotonic()+2)
            return found[2] if found else None
    except (NavBudget,OSError): return None

def north_star_month(memory, now, month, tz='UTC'):
    """One calendar month of north_star days in `tz` (cash fallback on), plus the first month
    with NAV data so the viewer can bound its picker. The day before the month is read only to
    seed the first day's delta, then dropped. A future month or one before the data is empty."""
    found=MONTH_KEY.match(month or '')
    if not found: raise ValueError('month must be YYYY-MM')
    z=zone(tz); y,m=int(found.group(1)),int(found.group(2))
    start=datetime(y,m,1).date(); nxt=datetime(y+(m==12),m%12+1,1).date()
    first_ts=nav_first_ts(memory/'dlmm_nav.jsonl')
    first_month=local_day(first_ts,z).isoformat()[:7] if first_ts is not None else None
    today=local_day(now,z)
    if start>today or first_month is None or month<first_month:
        ns={'tz':tz,'days':[],'status':'ok'}
    else:
        ns=north_star(memory,now,tz=tz,first=start-timedelta(days=1),last=nxt-timedelta(days=1),fallback=True)
        # Days before the journal's first row are not gaps in the evidence: leave them out.
        since=max(start,local_day(first_ts,z)).isoformat()
        ns['days']=[d for d in ns['days'] if d['day']>=since]
        ns['status']='partial' if any(incomplete(d['source']) for d in ns['days']) else 'ok'
    ns.update(month=month,first_month=first_month,current_month=today.isoformat()[:7])
    ns['positions']=panel(month_positions,memory,start,nxt,tz)
    return ns

def month_positions(memory, start, nxt, tz='UTC'):
    """Positions closed in [start, nxt) local days: count per day and the month's volume, win rate, fees,
    best win and average hold. One row per position: its last live exit in dlmm_closes.jsonl (dry runs
    skipped), joined to dlmm_realized.jsonl on position. Close time is the realized closed_at when known.
    Money comes only from realized rows; a missing figure is counted as unmeasured, never added as 0."""
    z=zone(tz); lo,hi=day_start(start,z),day_start(nxt,z)
    closes,cmeta=read_jsonl(memory/'dlmm_closes.jsonl'); real,rmeta=read_jsonl(memory/'dlmm_realized.jsonl')
    realized=keyed(real,'position',rmeta); last={}
    for r in closes:
        if r.get('event') not in (None,'exit') or r.get('dry_run') is True or not identifier(r.get('position')) or not number(r.get('ts')): continue
        last[r['position']]=r
    days={}; n=0; vol=[]; fees=[]; pnl=[]; holds=[]; unmeasured=0
    for p,r in last.items():
        z_=realized.get(p) or {}
        t=z_.get('closed_at') if number(z_.get('closed_at')) else r['ts']
        if not lo<=t<hi: continue
        n+=1; day=local_day(t,z).isoformat(); days[day]=days.get(day,0)+1
        if number(z_.get('deposit_sol')): vol.append(z_['deposit_sol'])
        if number(z_.get('fee_sol')): fees.append(z_['fee_sol'])
        if number(z_.get('realized_sol')): pnl.append(z_['realized_sol'])
        else: unmeasured+=1
        if number(r.get('age_min')) and r['age_min']>=0: holds.append(r['age_min'])
    return {'status':'partial' if incomplete(cmeta) or incomplete(rmeta) else 'ok','days':days,'positions':n,
            'volume_sol':sum(vol) if vol else None,'volume_measured':len(vol),
            'fees_sol':sum(fees) if fees else None,'fees_measured':len(fees),
            'win_rate_pct':100*sum(1 for v in pnl if v>0)/len(pnl) if pnl else None,'realized_measured':len(pnl),'realized_unmeasured':unmeasured,
            'best_win_sol':max(pnl) if pnl and max(pnl)>0 else None,
            'avg_hold_min':sum(holds)/len(holds) if holds else None,'hold_measured':len(holds),
            'basis':'Last live exit per position in dlmm_closes.jsonl, closed in the month (local days), joined to dlmm_realized.jsonl. '
                    'Volume = sum of deposit_sol; fees = sum of fee_sol; win rate = realized_sol > 0 over measured positions; '
                    'best win = largest positive realized_sol; hold = age_min at close. Unmeasured figures are counted, never 0.'}

_JSONL_MEMO={}

def read_jsonl(path, cap=64*1024*1024):
    """read_jsonl_uncached, reused within one collector process while the file's identity
    (inode, size, mtime) is unchanged: several panels parse the same journals (closes, wallet
    transactions, realized, Robinhood positions), once per viewer zone for some. Callers get
    their own list and meta, because some count into meta; rows are shared and read-only."""
    try:
        info=os.stat(path,follow_symlinks=False)
        sig=(str(path),cap,info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns)
    except OSError: sig=None
    hit=_JSONL_MEMO.get(sig) if sig else None
    if hit is None:
        hit=read_jsonl_uncached(path,cap)
        if sig: _JSONL_MEMO[sig]=hit
    return list(hit[0]),dict(hit[1])

def read_jsonl_uncached(path, cap=64*1024*1024):
    """Whole-file JSONL read for exact window sums; over `cap` the bridge is marked incomplete."""
    rows,meta=[],{'path':str(path),'status':'missing','invalid_lines':0}
    try:
        with open_regular(path) as f:
            size=os.fstat(f.fileno()).st_size
            if size>cap: meta.update(status='over_cap',bytes=size); return rows,meta
            data=f.read(cap+1)
            if len(data)>cap: meta.update(status='over_cap',bytes=len(data)); return rows,meta
        meta.update(status='ok',bytes=size)
        lines=data.splitlines()
        if data and not data.endswith(b'\n'): lines=lines[:-1];meta['partial_line']=True
        for index,line in enumerate(lines):
            if index>=100000: meta.update(status='over_row_cap',truncated=True); break
            if len(line)>1024*1024: meta['invalid_lines']+=1; continue
            try:
                row=json.loads(line)
                if isinstance(row,dict): rows.append(row)
                else: meta['invalid_lines']+=1
            except (ValueError,UnicodeDecodeError): meta['invalid_lines']+=1
    except FileNotFoundError: pass
    except OSError: meta['status']='unavailable'
    if meta['status']=='ok' and incomplete(meta): meta['status']='partial'
    return rows,meta

def keyed(rows, key, meta):
    result={}
    for row in rows:
        if not identifier(row.get(key)):
            meta['invalid_lines']+=1; meta['status']='partial'; continue
        result[row[key]]=row
    return result

def _token_marks(snap):
    return {t['mint']:t['mark_sol'] for t in snap.get('tokens') or [] if isinstance(t,dict) and identifier(t.get('mint')) and number(t.get('mark_sol'))}

def _inline_refund(r):
    ev=r.get('token_rent_evidence')
    if not isinstance(ev,dict): return None
    items=ev.get('refunded')
    if not isinstance(items,list): return None
    if items: return optional_sum(i.get('lamports') if isinstance(i,dict) and lamports(i.get('lamports')) else None for i in items)
    inline=ev.get('inline_closed',[])
    if not isinstance(inline,list) or (ev.get('refunds_unmeasured') and not inline): return None
    return optional_sum(i.get('pre_lamports') if isinstance(i,dict) and lamports(i.get('pre_lamports')) else None for i in inline)

def _funded(r):
    ev=r.get('token_rent_evidence')
    if not isinstance(ev,dict) or not isinstance(ev.get('funded'),list): return None
    return optional_sum(i.get('lamports') if isinstance(i,dict) and lamports(i.get('lamports')) else None for i in ev['funded'])

BRIDGE_NEED=('native_sol','spl_mark_sol','lp_mark_sol','refundable_rent_sol','known_asset_subtotal_sol','slot')

def nav_bridge(memory, now, days=14):
    """Decompose the change in known SOL over the last `days` into additive parts.
    Identity: Δknown = Σ wallet tx deltas + ΔSPL mark + ΔLP mark + Δrefundable rent.
    Port of the nav-bridge study; same per-lifecycle split, no new data source."""
    L=1e9; path=memory/'dlmm_nav.jsonl'
    sources={'nav_start':{},'nav_end':{}}
    b=nav_at(path,now,meta=sources['nav_end'])
    a=nav_at(path,b['ts']-days*86400,meta=sources['nav_start']) if b else None
    out={'basis':'Change in known SOL (native + SPL mark + LP mark + refundable rent) between two NAV snapshots. '
         'This is not NAV/ROI and is never withdrawal + fees - deposit; each component keeps its own basis.','days':days,'sources':sources}
    if not a or not b or a['ts']>=b['ts']:
        out['status']='insufficient_snapshots'; return out
    if not all(number(s.get(k)) for s in (a,b) for k in BRIDGE_NEED):
        out.update(status='unmeasured_snapshots',incomplete_sources=['nav_values']); return out
    kindrows,sources['transaction_kinds']=read_jsonl(memory/'dlmm_transactions.jsonl')
    kinds=keyed(kindrows,'signature',sources['transaction_kinds'])
    txrows,sources['wallet_transactions']=read_jsonl(memory/'dlmm_wallet_transactions.jsonl')
    realrows,sources['realized']=read_jsonl(memory/'dlmm_realized.jsonl')
    closerows,sources['closes']=read_jsonl(memory/'dlmm_closes.jsonl')
    txs=keyed(txrows,'signature',sources['wallet_transactions'])
    realized=keyed(realrows,'position',sources['realized'])
    mode={p:r['mode'] for p,r in keyed(closerows,'position',sources['closes']).items() if identifier(r.get('mode'))}
    values_unknown=[]
    if a.get('wallet_history_complete') is not True or b.get('wallet_history_complete') is not True:
        values_unknown.append('wallet_history_incomplete')
    win=[]
    for r in txs.values():
        if r.get('landed') is False: continue
        if not lamports(r.get('slot')):
            values_unknown.append('transaction_slot'); continue
        if a['slot']<r['slot']<=b['slot']: win.append(r)
    d_known=b['known_asset_subtotal_sol']-a['known_asset_subtotal_sol']
    d_native=b['native_sol']-a['native_sol']; d_rent=b['refundable_rent_sol']-a['refundable_rent_sol']
    d_lp=b['lp_mark_sol']-a['lp_mark_sol']; d_spl=b['spl_mark_sol']-a['spl_mark_sol']
    ma,mb=_token_marks(a),_token_marks(b)
    spl_both=sum(mb[m]-ma[m] for m in set(ma)&set(mb))
    fee={}; per_pos={}; unattr={}; perm=0
    add=lambda d,k,v:d.__setitem__(k,d.get(k,0)+v)
    for r in win:
        k=kinds.get(r.get('signature'),{})
        kind=k.get('kind') if identifier(k.get('kind')) else ('external' if r.get('classification')=='external_transfer' else 'unrecorded')
        if kind=='unrecorded': values_unknown.append('unattributed_transaction')
        for field in ('wallet_delta_lamports','fee_lamports','nonrefundable_account_cost_lamports'):
            if not lamports(r.get(field),field=='wallet_delta_lamports'): values_unknown.append(field)
        # Zero is used only for explicitly labeled measured subtotals below; totals
        # with missing evidence are nulled before returning, never called complete.
        r={**r,**{field:r[field] if lamports(r.get(field),field=='wallet_delta_lamports') else 0
                 for field in ('wallet_delta_lamports','fee_lamports','nonrefundable_account_cost_lamports')}}
        f=fee.setdefault(kind,{'n':0,'failed':0,'lamports':0})
        f['n']+=1; f['lamports']+=r.get('fee_lamports') or 0; f['failed']+=bool(r.get('failed'))
        perm+=r.get('nonrefundable_account_cost_lamports') or 0
        pos=r.get('event_position') or k.get('position')
        if not identifier(pos): pos=None
        delta,fl=r.get('wallet_delta_lamports') or 0,r.get('fee_lamports') or 0
        nonref=r.get('nonrefundable_account_cost_lamports') or 0
        if pos and kind in ('deploy','close','claim','swap'):
            p=per_pos.setdefault(pos,{}); add(p,'n_'+kind,1); add(p,'fee',fl)
            if kind=='swap':
                if not lamports(r.get('refundable_rent_locked_lamports')): values_unknown.append('refundable_rent_locked_lamports')
                locked=r.get('refundable_rent_locked_lamports') if lamports(r.get('refundable_rent_locked_lamports')) else 0
                refunded=_inline_refund(r)
                if refunded is None: values_unknown.append('ata_refunds')
                add(p,'swap_net',delta+fl+nonref+locked-(refunded or 0)); add(p,'ata_refund',refunded or 0); add(p,'swap_rent_locked',locked)
            else:
                funded=_funded(r)
                if funded is None: values_unknown.append('ata_funding')
                add(p,'lp_cash',delta+fl+nonref); add(p,'ata_funded',funded or 0); add(p,'closed',r.get('position_account_closed') is True)
        else:
            add(unattr,kind,delta+fl+nonref); add(unattr,'ext',r.get('external_flow_lamports') or 0)
    R=TV=SW=0.0; complete=0; partial={'n':0,'cash':0.0,'unmeasured_realized':0}; by_mode={}
    for pos,p in per_pos.items():
        rz=(realized.get(pos) or {}).get('realized_sol')
        if not (p.get('n_deploy',0)>=1 and p.get('closed',0)>=1 and number(rz)):
            partial['n']+=1; partial['unmeasured_realized']+=bool(pos in realized and not number(rz))
            partial['cash']+=(p.get('lp_cash',0)+p.get('swap_net',0)+p.get('ata_refund',0)-p.get('swap_rent_locked',0))/L
            continue
        complete+=1
        lp_native=(p.get('lp_cash',0)+p.get('ata_funded',0))/L
        tv,sw=rz-lp_native,p.get('swap_net',0)/L
        R+=rz; TV+=tv; SW+=sw
        m=by_mode.setdefault(mode.get(pos,'unknown'),{'n':0,'realized_sol':0.0,'fees_sol':0.0,'swap_residual_sol':0.0,'ata_rent_left_sol':0.0})
        m['n']+=1; m['realized_sol']+=rz; m['fees_sol']-=p.get('fee',0)/L; m['swap_residual_sol']+=sw-tv
        m['ata_rent_left_sol']+=(p.get('ata_funded',0)+p.get('swap_rent_locked',0)-p.get('ata_refund',0))/L
    fees_total=sum(v['lamports'] for v in fee.values())/L
    ata_left=sum(v['ata_rent_left_sol'] for v in by_mode.values())
    rent_ledger=d_rent-ata_left+(unattr.get('rent_reclaim',0)+unattr.get('swap',0))/L
    unattributed=sum(v for k,v in unattr.items() if k not in ('rent_reclaim','swap','external','ext'))/L
    comps=[('lp_realized','LP realized (Meteora flows, complete lifecycles)',R),
           ('network_fees','Network fees, all transactions incl. failed',-fees_total),
           ('rent_permanent','Rent: permanent account cost',-perm/L),
           ('rent_ledger','Rent: ledger mismatch (Δrent vs locks, refunds, reclaims)',rent_ledger),
           ('swap_residual','Swap residual (settlement proceeds - Meteora token value)',SW-TV),
           ('spl_mark','SPL mark change, tokens priced at both ends',spl_both),
           ('lp_unrealized','Unrealized: Δ LP mark',d_lp),
           ('external','External transfers',unattr.get('external',0)/L),
           ('unattributed_cash','Unattributed cash (never assumed to be rent)',unattributed),
           ('partial_lifecycles','Partial lifecycles straddling the window',partial['cash']),
           ('spl_coverage','SPL valuation coverage (priced at one end only)',d_spl-spl_both)]
    comps.append(('unexplained','Unexplained residual',d_known-sum(v for _,_,v in comps)))
    # dlmm_closes.jsonl only labels modes here. Legacy corrupt lines are reported; they make the
    # bridge incomplete only when a complete lifecycle in this window has no mode label.
    closes_meta=sources['closes']
    mode_unknown=sum(v['n'] for k,v in by_mode.items() if k=='unknown')
    out['closes_invalid_lines']=closes_meta.get('invalid_lines',0); out['mode_unknown']=mode_unknown
    closes_ok=(closes_meta.get('status') in ('ok','partial') and not closes_meta.get('truncated')
               and not closes_meta.get('partial_line') and (closes_meta.get('status')=='ok' or closes_meta.get('invalid_lines'))
               and mode_unknown==0)
    incomplete_sources=[k for k,m in sources.items() if incomplete(m) and not (k=='closes' and closes_ok)]
    tx_delta=optional_sum(r.get('wallet_delta_lamports') if lamports(r.get('wallet_delta_lamports'),True) else None for r in win)
    if incomplete(sources['wallet_transactions']) or 'transaction_slot' in values_unknown or 'wallet_history_incomplete' in values_unknown: tx_delta=None
    unknown=set(values_unknown)
    component_rows=[]
    for key,label,value in comps:
        # Component attribution needs all journals and value fields; raw NAV
        # deltas can remain measured independently of that decomposition.
        known=not incomplete_sources and not unknown
        if key in ('spl_mark','spl_coverage','lp_unrealized'): known=not any(incomplete(sources[x]) for x in ('nav_start','nav_end'))
        if key=='network_fees': known=not incomplete(sources['wallet_transactions']) and not unknown.intersection(('fee_lamports','transaction_slot','wallet_history_incomplete'))
        if key=='rent_permanent': known=not incomplete(sources['wallet_transactions']) and not unknown.intersection(('nonrefundable_account_cost_lamports','transaction_slot','wallet_history_incomplete'))
        # 'component', not 'key': a bare 'key' field is a credential name to the shared sensor.
        component_rows.append(dict(component=key,label=label,sol=value if known else None,measured_subtotal_sol=value if key!='unexplained' else None))
    if any(c['sol'] is None for c in component_rows[:-1]): component_rows[-1]['sol']=None
    out.update(status='incomplete_sources' if incomplete_sources else 'unmeasured_values' if unknown else 'ok', incomplete_sources=incomplete_sources,
               incomplete_values=sorted(unknown),
               start_ts=a['ts'],end_ts=b['ts'],slots=[a['slot'],b['slot']],d_known_sol=d_known,d_native_sol=d_native,
               sum_tx_delta_sol=None if tx_delta is None else tx_delta/L,transactions=len(win),
               native_identity_exact=None if tx_delta is None else abs(tx_delta/L-d_native)<1e-9,
               components=component_rows,
               fees_by_kind={k:{'n':v['n'],'failed':v['failed'],'sol':v['lamports']/L if not incomplete(sources['wallet_transactions']) and not unknown.intersection(('fee_lamports','transaction_slot','wallet_history_incomplete')) else None} for k,v in sorted(fee.items())},
               positions={'complete':complete,'partial':partial['n'],'realized_unmeasured':partial['unmeasured_realized']},
               by_mode=by_mode if not incomplete_sources and not unknown else {},
               unpriced_tokens=[sum(1 for t in s.get('tokens') or [] if isinstance(t,dict) and t.get('mark_sol') is None) for s in (a,b)])
    return out

def dust_ledger(memory, since, run=None, until=None):
    """Deduped receipts are claims. Only finalized balance/account facts verify them.
    The quote is always an off-chain receipt valuation, never on-chain income.
    Missing evidence makes window totals unknown; measured subtotals stay labeled.
    """
    argv=['journalctl','--user','-u','azimuth-sol-rent.service','--since','@%d'%int(since),
          '-n','5000','-o','short-unix','--no-pager']
    out=dict(since=since,status='unavailable',runs=None,executed_tx=0,failed_without_tx=0,deferred=0,
             closed_accounts=0,burned_accounts=0,rent_recovered_lamports=None,fee_lamports=None,
             forfeited_quote_lamports=None,liquid_native_gain_sol=None,nav_effect_sol=None,
             violations=[],rules_complete=False,tx_not_ingested=0,errors=[],duplicates=0,
             source='Rent unit journal; at most 5000 lines / 2 MiB combined output since cutover',
             source_metadata={},transactions=[])
    try: result=(run or bounded_run)(argv,capture_output=True,text=True,timeout=5)
    except (OSError,subprocess.TimeoutExpired): return out
    capture=getattr(result,'capture_status','ok'); text=result.stdout
    size=len(text.encode())+len(getattr(result,'stderr','').encode())
    source=dict(status=capture,returncode=getattr(result,'returncode',None),bytes=size,byte_cap=2*1024*1024)
    out['source_metadata']['journal']=source
    if source['returncode']!=0 or capture!='ok' or size>source['byte_cap']:
        source['status']=capture if capture!='ok' else 'over_cap' if size>source['byte_cap'] else 'command_failed'
        return out
    lines=text.splitlines(); source['lines']=len(lines)
    source['truncated']=len(lines)>=5000
    if source['truncated']: source['status']='partial'
    facts_rows,facts_meta=read_jsonl(memory/'dlmm_wallet_transactions.jsonl')
    facts=keyed(facts_rows,'signature',facts_meta); out['source_metadata']['wallet_transactions']=facts_meta
    receipts={}; reasons={}; invalid=0; out['runs']=0
    for line in lines:
        head,_,body=line.partition(' ')
        if '{' not in body: continue
        try: row=json.loads(body[body.index('{'):]); stamp=float(head)
        except ValueError: invalid+=1; continue
        if not number(stamp) or stamp<since: continue
        if until is not None and stamp>until: continue  # receipts after the window end belong to the next one
        if not isinstance(row,dict): invalid+=1; continue
        if 'success' not in row and 'txHash' not in row: continue
        out['runs']+=1
        if row.get('deferred'): out['deferred']+=1
        if row.get('success') is False and not row.get('txHash'):
            out['failed_without_tx']+=1
            reason=clean(str(row.get('error') or row.get('reason') or 'unknown'))[:120]
            reasons[reason]=reasons.get(reason,0)+1
        if row.get('dry_run') is not False: continue
        sig=row.get('txHash')
        if not identifier(sig):
            if sig is not None: invalid+=1
            continue
        if sig in receipts:
            out['duplicates']+=1
            if row!=receipts[sig][1]: receipts[sig]=(stamp,receipts[sig][1],True)
            continue
        receipts[sig]=(stamp,row,False)
    source['invalid_lines']=invalid
    if invalid: source['status']='partial'
    out['errors']=[dict(reason=k,count=v) for k,v in sorted(reasons.items())]
    out['executed_tx']=len(receipts)  # submitted receipt signatures, not confirmed closes
    claimed=dict(transactions=len(receipts),closed_accounts=0,burned_accounts=0)
    claim_rent=[]; claim_fee=[]; claim_quote=[]
    verified=dict(transactions=0,failed=0,unlanded=0,unknown=0,closed_accounts=0,burned_accounts=0,
                  rent_recovered_lamports=0,fee_lamports=0,wallet_delta_lamports=0,forfeited_quote_lamports=0)
    complete=not incomplete(source) and not incomplete(facts_meta); rules_complete=complete
    all_fees=True; all_cash=True; all_rent=True; all_quotes=True
    for sig,(stamp,row,conflict) in receipts.items():
        accounts=row.get('accounts')
        if not isinstance(accounts,list) or any(not isinstance(a,dict) for a in accounts): accounts=[]; conflict=True
        burns=[a for a in accounts if a.get('burn_raw') not in (None,'0',0)]
        rent=optional_sum(a.get('rent_lamports') if lamports(a.get('rent_lamports')) else None for a in accounts)
        quote=optional_sum(a.get('quote_lamports') if lamports(a.get('quote_lamports')) else None for a in burns)
        claimed['closed_accounts']+=len(accounts); claimed['burned_accounts']+=len(burns)
        claim_rent.append(rent); claim_quote.append(quote)
        claim_fee.append(row.get('fee_lamports') if lamports(row.get('fee_lamports')) else None)
        fact=facts.get(sig); detail=dict(signature=sig,time=stamp,status='unknown')
        out['transactions'].append(detail)
        if fact is None: out['tx_not_ingested']+=1
        landed=bool(fact and fact.get('landed') is not False and
                    (fact.get('landed') is True or (lamports(fact.get('slot')) and fact['slot']>0
                     and fact.get('basis')=='finalized_transaction_balances') or
                     (fact.get('failed') is True and lamports(fact.get('fee_lamports')) and lamports(fact.get('wallet_delta_lamports'),True))))
        if fact and fact.get('landed') is False:
            detail['status']='unlanded'; verified['unlanded']+=1
            # No transaction fee is attributed to a transaction proved never landed.
            continue
        if not landed or type(fact.get('failed')) is not bool or conflict:
            verified['unknown']+=1; complete=False; rules_complete=False
            all_fees=all_cash=all_rent=all_quotes=False; continue
        fee=fact.get('fee_lamports'); delta=fact.get('wallet_delta_lamports')
        if lamports(fee): verified['fee_lamports']+=fee
        else: all_fees=False
        if lamports(delta,True): verified['wallet_delta_lamports']+=delta
        else: all_cash=False
        if fact['failed'] is True:
            detail['status']='failed'; verified['failed']+=1
            if burns: out['violations'].append(dict(rule='burn transaction failed on-chain',signature=sig,time=stamp))
            continue  # Atomic failure: no close, rent credit or burned quote.
        verified['transactions']+=1; detail['status']='landed'
        ev=fact.get('token_rent_evidence')
        evidence=ev if isinstance(ev,dict) else {}
        closed={}
        for key,amount in (('refunded','lamports'),('inline_closed','pre_lamports')):
            for a in evidence.get(key) or []:
                if isinstance(a,dict) and identifier(a.get('account')) and lamports(a.get(amount)):
                    closed[a['account']]=(a[amount],a.get('mint'))
        matched=(bool(accounts) and len({a.get('account') for a in accounts if identifier(a.get('account'))})==len(accounts)
                 and all(identifier(a.get('account')) and identifier(a.get('mint'))
                         and closed.get(a['account'])==(a.get('rent_lamports'),a['mint']) for a in accounts)
                 and rent is not None and lamports(fee) and lamports(delta,True) and delta+fee==rent)
        if not matched:
            detail['account_evidence']='unmeasured'; all_rent=all_quotes=False; rules_complete=False; complete=False
            continue
        verified['closed_accounts']+=len(accounts); verified['rent_recovered_lamports']+=rent
        # Mint delta evidence binds the claimed burn quantity to this transaction.
        deltas=fact.get('token_deltas_raw') or {}; expected={}; burn_ok=isinstance(deltas,dict)
        for a in burns:
            raw=a.get('burn_raw'); mint=a.get('mint')
            if not identifier(mint) or not isinstance(raw,str) or not re.fullmatch(r'[0-9]{1,39}',raw): burn_ok=False; continue
            expected[mint]=expected.get(mint,0)+int(raw)
        burn_ok=burn_ok and all(deltas.get(m)==str(-v) for m,v in expected.items())
        if burn_ok:
            verified['burned_accounts']+=len(burns)
            if quote is not None: verified['forfeited_quote_lamports']+=quote
            else: all_quotes=False; rules_complete=False
        else: all_quotes=False; rules_complete=False; complete=False
        for a in burns:
            q=a.get('quote_lamports'); rent_a=a.get('rent_lamports')
            if lamports(q) and lamports(rent_a) and q*2>rent_a:
                out['violations'].append(dict(rule='quote above half rent',signature=sig,time=stamp))
        if burns and number(quote) and lamports(fee) and fee+quote>=rent:
            out['violations'].append(dict(rule='fee + forfeited >= rent',signature=sig,time=stamp))
    claimed.update(rent_recovered_lamports=optional_sum(claim_rent),fee_lamports=optional_sum(claim_fee),
                   forfeited_quote_lamports=optional_sum(claim_quote))
    coverage=not incomplete(source) and not incomplete(facts_meta)
    out.update(receipt_claimed=claimed,verified_subtotal=verified,closed_accounts=verified['closed_accounts'],burned_accounts=verified['burned_accounts'])
    for key,measured in (('rent_recovered_lamports',all_rent),('fee_lamports',all_fees),('forfeited_quote_lamports',all_quotes)):
        out[key]=verified[key] if coverage and measured else None
    if coverage and all_cash: out['liquid_native_gain_sol']=verified['wallet_delta_lamports']/1e9
    if out['fee_lamports'] is not None and out['forfeited_quote_lamports'] is not None:
        out['nav_effect_sol']=-(out['fee_lamports']+out['forfeited_quote_lamports'])/1e9
    out['rules_complete']=rules_complete and all_fees and all_quotes and all_rent
    out['status']='ok' if complete and all_fees and all_cash and all_quotes and all_rent else 'partial'
    return out

def realized_by_mode(memory, since, tz='UTC'):
    """Per local day in `tz` and mode, closes since the cutover from dlmm_realized.jsonl (the arbiter).
    A null realized figure is counted as unmeasured, never added as 0."""
    realrows,meta=read_jsonl(memory/'dlmm_realized.jsonl')
    closerows,closemeta=read_jsonl(memory/'dlmm_closes.jsonl')
    mode={p:r['mode'] for p,r in keyed(closerows,'position',closemeta).items() if identifier(r.get('mode'))}
    days={}; z=zone(tz)
    for r in keyed(realrows,'position',meta).values():
        t=r.get('closed_at')
        if not number(t): meta['status']='partial'; meta['invalid_lines']+=1; continue
        if t<since: continue
        day=local_day(t,z).isoformat(); m=mode.get(r.get('position'),'unknown')
        cell=days.setdefault(day,{}).setdefault(m,{'closes':0,'measured':0,'unmeasured':0,'realized_sol':None})
        cell['closes']+=1
        if number(r.get('realized_sol')): cell['measured']+=1; cell['realized_sol']=(cell['realized_sol'] or 0)+r['realized_sol']
        else: cell['unmeasured']+=1
    return {'tz':tz,'since':since,'status':'partial' if incomplete(meta) or incomplete(closemeta) else 'ok','sources':{'realized':meta,'closes':closemeta},'days':days,'basis':'Measured subtotal of realized_sol by close time (local day in the viewer time zone) and mode. Null realized = unmeasured; a wholly unmeasured cohort is Unknown, not 0.'}

def _closes_in(closerows, lo, hi):
    """Positions with an exit row in (lo, hi]. dlmm_closes.jsonl carries no success flag."""
    return {r['position'] for r in closerows if r.get('event') in (None,'exit') and identifier(r.get('position'))
            and number(r.get('ts')) and lo<r['ts']<=hi}

def growth_today(memory, now, tz='UTC', run=None):
    """Today's change in native SOL (local day in `tz`), split into measured parts:
    realized LP (dlmm_realized, the arbiter), rent reclaimed (rent unit: closed-account rent minus
    forfeited quotes), network fees, external transfers, and other (the residual). Window = the last
    NAV snapshot before local midnight -> the latest snapshot. A part with missing evidence is None
    (unmeasured), never 0, and then `other` is None too."""
    L=1e9; z=zone(tz); path=memory/'dlmm_nav.jsonl'; today=local_day(now,z)
    sources={'nav_start':{},'nav_end':{}}; need=('native_sol','slot')
    b=nav_at(path,now,need=need,meta=sources['nav_end'])
    a=nav_at(path,day_start(today,z)-1e-3,need=need,meta=sources['nav_start'])
    out={'tz':tz,'day':today.isoformat(),'sources':sources,
         'basis':'Δ native SOL from the last NAV snapshot before local midnight to the latest snapshot. '
                 'realized_lp = realized_sol of positions closed in the window (dlmm_realized.jsonl); '
                 'rent_reclaimed = rent recovered by the rent unit minus forfeited quote valuations; '
                 'network_fees = fees of every landed wallet transaction in the slot window; '
                 'external = transfers classified external; other = Δ native minus those parts '
                 '(principal moved into/out of open LP, swap settlement, close-path ATA rent; forfeited quotes are '
                 'not native flows, so other carries them back).'}
    if not a or not b or a['ts']>=b['ts'] or not lamports(a.get('slot')) or not lamports(b.get('slot')):
        out['status']='insufficient_snapshots'; return out
    d_native=b['native_sol']-a['native_sol']
    diff=lambda k:b[k]-a[k] if number(a.get(k)) and number(b.get(k)) else None
    out.update(start_ts=a['ts'],end_ts=b['ts'],native_start_sol=a['native_sol'],native_end_sol=b['native_sol'],
               d_native_sol=d_native,d_lp_mark_sol=diff('lp_mark_sol'),d_refundable_rent_sol=diff('refundable_rent_sol'))
    # Realized LP: union of close-journal exits and realized rows dated in the window.
    realrows,sources['realized']=read_jsonl(memory/'dlmm_realized.jsonl')
    closerows,sources['closes']=read_jsonl(memory/'dlmm_closes.jsonl')
    realized=keyed(realrows,'position',sources['realized'])
    closed=_closes_in(closerows,a['ts'],b['ts'])|{p for p,r in realized.items() if number(r.get('closed_at')) and a['ts']<r['closed_at']<=b['ts']}
    measured=[realized[p]['realized_sol'] for p in closed if p in realized and number(realized[p].get('realized_sol'))]
    pending=len(closed)-len(measured)
    rz_known=pending==0 and not incomplete(sources['realized']) and not incomplete(sources['closes'])
    # Fees and external transfers: wallet transactions in the slot window.
    txrows,sources['wallet_transactions']=read_jsonl(memory/'dlmm_wallet_transactions.jsonl')
    fees=ext=0; tx_known=(not incomplete(sources['wallet_transactions']) and a.get('wallet_history_complete') is True
                          and b.get('wallet_history_complete') is True); n=0
    for r in keyed(txrows,'signature',sources['wallet_transactions']).values():
        if r.get('landed') is False: continue
        if not lamports(r.get('slot')): tx_known=False; continue
        if not a['slot']<r['slot']<=b['slot']: continue
        n+=1
        if lamports(r.get('fee_lamports')): fees+=r['fee_lamports']
        else: tx_known=False
        if r.get('classification')=='external_transfer':
            if lamports(r.get('wallet_delta_lamports'),True): ext+=r['wallet_delta_lamports']+(r.get('fee_lamports') or 0)
            else: tx_known=False
    dust=dust_ledger(memory,a['ts'],run,until=b['ts']); sources['rent_unit']=dust.get('source_metadata',{}).get('journal',{'status':dust.get('status')})
    rent,quote=dust.get('rent_recovered_lamports'),dust.get('forfeited_quote_lamports')
    rent_known=rent is not None and quote is not None; vs=dust.get('verified_subtotal') or {}
    comps=[dict(component='realized_lp',label='Realized LP (closed positions, arbiter)',sol=sum(measured) if rz_known else None,
                measured_subtotal_sol=sum(measured),closes=len(closed),pending=pending),
           dict(component='rent_reclaimed',label='Rent reclaimed (closed accounts − forfeited quotes)',
                sol=(rent-quote)/L if rent_known else None,rent_recovered_sol=None if rent is None else rent/L,
                forfeited_quote_sol=None if quote is None else quote/L,closed_accounts=dust.get('closed_accounts'),
                measured_subtotal_sol=(vs.get('rent_recovered_lamports',0)-vs.get('forfeited_quote_lamports',0))/L,
                pending=vs.get('unknown') or 0),
           dict(component='network_fees',label='Network fees (all landed transactions)',sol=-fees/L if tx_known else None,transactions=n),
           dict(component='external',label='External transfers',sol=ext/L if tx_known else None)]
    parts=[c['sol'] for c in comps]
    comps.append(dict(component='other',label='Other (principal in/out of open LP, swaps, close rent)',
                      sol=d_native-sum(parts) if all(number(v) for v in parts) else None))
    out.update(components=comps,status='ok' if all(number(c['sol']) for c in comps) else 'partial')
    return out

GEOMETRY_REPORT='skills/solana-dlmm/scripts/dlmm_geometry_shadow_report.py'

def experiments(profile, since, now, run=None):
    """Live shadow/canary studies and their n so far. Counts only: outcomes stay with each study's
    own pre-registered report, so the dashboard never becomes a place to peek at a canary."""
    memory=profile/'memories'; run=run or bounded_run
    rows,meta=read_jsonl(memory/'dlmm_geometry_shadow.jsonl')
    entries=[r for r in rows if r.get('kind')=='entry']
    geo={'entries':len(entries),'live_entries':sum(1 for r in entries if not r.get('dry_run')),
         'first_ts':min((r['ts'] for r in entries if number(r.get('ts'))),default=None),'source':meta,'report':{'status':'missing'}}
    try:
        obs=os.stat(memory/'dlmm_geometry_shadow_obs.jsonl',follow_symlinks=False); geo['obs_bytes']=obs.st_size
    except OSError: geo['obs_bytes']=None
    script=profile/GEOMETRY_REPORT
    if script.is_file():
        try:
            res=run(['python3',str(script),'--profile',str(profile)],timeout=6,cap=1024*1024)
            if getattr(res,'capture_status','ok')!='ok' or res.returncode!=0: geo['report']={'status':'failed'}
            else:
                rep,_=json.JSONDecoder().raw_decode(res.stdout.lstrip())
                geo['report']={'status':'ok',**select(rep,'verdict entries closed open_positions treated pools days identical_arms gate')}
        except (OSError,ValueError,AttributeError): geo['report']={'status':'failed'}
    closes,cmeta=read_jsonl(memory/'dlmm_closes.jsonl'); last={}
    for r in closes:
        if r.get('event') in (None,'exit') and r.get('hold_canary_arm') in ('A','B') and identifier(r.get('position')) and number(r.get('ts')):
            last[r['position']]=r
    arms={k:sum(1 for r in last.values() if r['hold_canary_arm']==k) for k in ('A','B')}
    canary={'arms':arms,'closes':len(last),'first_ts':min((r['ts'] for r in last.values()),default=None),
            'last_ts':max((r['ts'] for r in last.values()),default=None),'source':cmeta}
    n=hits=0; drifts=[]; last_ts=None
    for path in recent_entries(memory/'dlmm_entries',limit=2000):
        try:
            if path.stat().st_mtime<since: break  # newest first
            raw=read_regular(path,1024*1024)
        except (OSError,ValueError): continue
        n+=1
        if b'active_bin_reanchor' not in raw: continue
        try: ra=json.loads(raw).get('active_bin_reanchor')
        except ValueError: continue
        if not isinstance(ra,dict): continue
        hits+=1
        if number(ra.get('drift')): drifts.append(abs(ra['drift']))
    reanchor={'entries':n,'reanchored':hits,'max_drift_bins':max(drifts,default=None),'since':since}
    seen=lambda m:m.get('status')=='missing' or not incomplete(m)  # no journal yet = nothing recorded yet
    return {'collected_at':now,'status':'ok' if seen(meta) and seen(cmeta) else 'partial',
            'geometry_shadow':geo,'hold_canary':canary,'active_bin_reanchor':reanchor,
            'basis':'Counts only, read-only. Geometry shadow: dlmm_geometry_shadow.jsonl entry rows, verdict and paired '
                    'closes from dlmm_geometry_shadow_report.py (its own pre-registered gate). Hold canary: last exit row '
                    'per position in dlmm_closes.jsonl carrying hold_canary_arm (labeled only while the canary is on). '
                    'Re-anchor: dlmm_entries files modified since the cutover that record active_bin_reanchor.'}

# Robinhood Chain (Uniswap v3/v4). Read only: executor/monitor journals, systemd state and unit journals;
# no RPC. Ether has two spellings (v3 WETH, v4 native ETH), so both settle as ETH; USDG is never summed with it.
RH_UNIT = 'azimuth-rh-monitor.service'
RH_ASSET = {'WETH':'ETH','ETH':'ETH','USDG':'USDG'}
RH_HEX64 = re.compile(r'\b(?:0x)?[0-9a-fA-F]{64}\b')
RH_LOG_CAP = 1000

def rh_redact(text):
    """The shared redaction (URLs, rest of any secret-bearing line) plus every 64-hex string, which can be a
    private key (transaction hashes look the same and are masked too)."""
    return RH_HEX64.sub('[64-hex masked]', redact_text(str(text)))[:2000]

def rh_time(v):
    return None if not number(v) else v/1000 if v > 1e12 else v

def rh_asset(symbol):
    """ETH (WETH or native) or USDG; anything else has no known unit and is never summed."""
    return RH_ASSET.get(symbol.upper()) if isinstance(symbol, str) else None

def rh_float(v):
    try: f = float(v)
    except (TypeError, ValueError): return None
    return f if math.isfinite(f) else None

def rh_key(row, proto):
    t = row.get('tokenId')
    return (row.get('protocol') or proto, str(t)) if isinstance(t, (str, int)) and str(t) else None

def rh_messages(stdout):
    for line in stdout.splitlines():
        try: e = json.loads(line)
        except ValueError: continue
        msg = e.get('MESSAGE')
        if isinstance(msg, list): msg = bytes(x for x in msg if isinstance(x, int) and 0 <= x < 256).decode('utf-8', 'replace')
        if not isinstance(msg, str): continue
        try: t = int(e.get('__REALTIME_TIMESTAMP'))/1e6
        except (TypeError, ValueError): t = None
        yield t, msg

def rh_journal(argv, unit, run):
    try: out = run(argv, timeout=10, cap=4*1024*1024)
    except OSError: return [], {'unit':unit, 'status':'unavailable', 'lines':0}
    status = getattr(out, 'capture_status', 'ok')
    rows = [{'time':t, 'unit':unit, 'line':rh_redact(m)} for t, m in rh_messages(out.stdout)]
    return rows, {'unit':unit, 'status':status if status != 'ok' else 'ok' if out.returncode in (0, 1) else 'unavailable', 'lines':len(rows)}

def scanner_config(run):
    """Both config lines the scanner logs once at startup ("scanner: started (...)" and, when a Robinhood mode is on,
    "scanner: robinhood deploy (...)"), read from the current azimuth.service run only. Unread = status unknown."""
    cfg = {'status':'unknown', 'flags':{}, 'deploy':None, 'note':'No scanner start line was found for the current azimuth.service run.'}
    try:
        start = run(['systemctl','--user','show','azimuth.service','--timestamp=unix','-p','ActiveEnterTimestamp','--value'], timeout=4).stdout.strip().lstrip('@')
        if not start.isdigit() or int(start) <= 0:
            cfg['note'] = 'azimuth.service is not running; its modes are unknown.'
            return cfg
        t = int(start)
        # The scanner logs its config once at startup, so a five-minute window keeps this read cheap.
        out = run(['journalctl','--user','-u','azimuth.service','--since','@%d' % t,'--until','@%d' % (t+300),'--grep','scanner: (started|robinhood deploy) \\(','-n','4','-o','json','--output-fields=MESSAGE','--no-pager'], timeout=8, cap=256*1024)
        for _, msg in rh_messages(out.stdout):
            if 'scanner: started (' in msg:
                flags = {k: v == 'true' for k, v in re.findall(r'\b([a-z][a-z-]*)=(true|false)\b', msg)}
                if flags: cfg.update(status='ok', started_at=t, flags=flags, note='From the scanner start line of the current azimuth.service run.')
            elif 'scanner: robinhood deploy (' in msg:
                # Fields are ", "-separated; the modes value itself is a bare comma list ("fresh,turnover").
                inner = msg.split('scanner: robinhood deploy (', 1)[1].rsplit(')', 1)[0]
                kv = dict(x.split('=', 1) for x in inner.split(', ') if '=' in x)
                modes = kv.get('modes', '').strip()
                cfg['deploy'] = {'enabled':kv.get('enabled') == 'true', 'executor':kv.get('executor') == 'true', 'v4executor':kv.get('v4executor') == 'true',
                                 'modes':[] if modes in ('', 'none') else [m.strip() for m in modes.split(',') if m.strip()]}
    except OSError: pass
    return cfg

def rh_status(run):
    """Monitor unit state, and the Robinhood toggles from the scanner's own start line."""
    try:
        out = run(['systemctl','--user','show',RH_UNIT,'--property=Id,LoadState,ActiveState,SubState,UnitFileState,Result,ActiveEnterTimestamp,InactiveEnterTimestamp'], timeout=4)
        unit = dict(l.split('=', 1) for l in out.stdout.splitlines() if '=' in l)
    except OSError: unit = {}
    unit = unit or {'Id':RH_UNIT, 'ActiveState':'unknown'}
    cfg = scanner_config(run)
    flags = {k: v for k, v in cfg['flags'].items() if k == 'robinhood' or k.startswith('rh-')}
    modes = {'status':cfg['status'] if flags or cfg['status'] != 'ok' else 'unknown', 'flags':flags, 'note':cfg['note']}
    if flags: modes['started_at'] = cfg['started_at']
    return unit, modes

SOL_MODES = ('casual','multiday','turnover','pulse')
VENUE_UNITS = ('azimuth.service','azimuth-sol-monitor.service',RH_UNIT)

def venue_state(cfg, units):
    """Header status per venue from the scanner's own config lines and unit states; never inferred.
    state: live (entries on, exit monitor up) | observe (Robinhood scans but cannot deploy) | down (entries on,
    exit monitor not active) | off | unknown (config or unit state unread)."""
    daemon = units.get('azimuth.service')
    def one(state, label, why): return {'state':state, 'label':label, 'basis':why}
    if daemon is None or daemon == 'unknown':
        u = one('unknown', 'unknown', 'azimuth.service state could not be read.'); return {'solana':u, 'robinhood':dict(u)}
    if daemon != 'active':
        u = one('off', 'daemon stopped', 'azimuth.service is %s: nothing scans.' % daemon); return {'solana':u, 'robinhood':dict(u)}
    if cfg.get('status') != 'ok':
        u = one('unknown', 'unknown', cfg.get('note') or 'Scanner start line not read.'); return {'solana':u, 'robinhood':dict(u)}
    flags = cfg.get('flags') or {}
    sol = [m for m in SOL_MODES if flags.get(m)]
    mon = units.get('azimuth-sol-monitor.service')
    if not sol: solana = one('off', 'entries off', 'No Solana entry mode is on in the scanner start line.')
    elif mon != 'active': solana = one('down', 'monitor %s' % (mon or 'unknown'), 'Entry modes %s are on but azimuth-sol-monitor is %s.' % ('+'.join(sol), mon or 'unknown'))
    else: solana = one('live', '%s live' % '+'.join(sol), 'Scanner start line: %s=true; azimuth-sol-monitor active.' % ', '.join(sol))
    rh = [k for k, v in flags.items() if v and (k == 'robinhood' or k.startswith('rh-'))]
    dep = cfg.get('deploy')
    if not rh: robin = one('off', 'off', 'No Robinhood mode is on in the scanner start line.')
    elif not isinstance(dep, dict): robin = one('unknown', 'unknown', 'Robinhood modes are on but the scanner deploy line was not read.')
    else:
        # Mirrors scanner.go: a batch deploys only with the toggle on, an executor configured and its mode listed.
        names = {('fresh' if k == 'robinhood' else k[3:]) for k in rh}
        deploys = dep.get('enabled') and (dep.get('executor') or dep.get('v4executor')) and bool(names & set(dep.get('modes') or []))
        rmon = units.get(RH_UNIT)
        if not deploys: robin = one('observe', 'observe-only', 'Modes %s scan; deploy line: enabled=%s, no deploying mode.' % (', '.join(sorted(rh)), str(bool(dep.get('enabled'))).lower()))
        elif rmon != 'active': robin = one('down', 'monitor %s' % (rmon or 'unknown'), 'Deploy is on but azimuth-rh-monitor is %s.' % (rmon or 'unknown'))
        else: robin = one('live', 'live', 'Deploy is on for %s; azimuth-rh-monitor active.' % ', '.join(sorted(names & set(dep['modes']))))
    return {'solana':solana, 'robinhood':robin}

def risk_guard(env=None):
    """The wallet drawdown guard (dlmm_risk_guard.py, azimuth-risk-guard.timer), one line's worth.
    The pause file is authoritative (the executor reads it); risk_status.json has the drawdown."""
    env = os.environ if env is None else env
    sd = Path(env.get('AZIMUTH_RISK_STATE_DIR') or Path.home()/'.local/state/azimuth')
    pause_file = Path(env.get('AZIMUTH_RISK_PAUSE_FILE') or sd/'risk_pause.json')
    def load(path):
        try: obj = json.loads(read_regular(path, 64*1024))
        except FileNotFoundError: return None, None
        except (OSError, ValueError): return None, 'unreadable'
        return (obj, None) if isinstance(obj, dict) else (None, 'unreadable')
    status, status_err = load(sd/'risk_status.json')
    pause, pause_err = load(pause_file)
    if status is None and pause is None and not (status_err or pause_err):
        return {'state':'not installed','basis':'No risk guard state: install.sh --with-risk-guard, then --init-hwm.'}
    status = status or {}
    if pause_err or (pause is not None and not isinstance(pause.get('paused'), bool)):
        paused, reason = True, 'pause file unreadable: the executor refuses entries'
    else:
        paused = bool(pause and pause['paused'])
        reason = (pause or {}).get('reason') if paused else None
    kind = None
    if paused:  # a pause with no kind predates kinds and is manual, like a drawdown pause
        kind = pause.get('kind') if isinstance(pause, dict) and pause.get('kind') in ('drawdown','evidence') else 'drawdown'
    keep = lambda v: v if type(v) in (int, float) and math.isfinite(v) else None
    return {'state':'paused' if paused else 'allowed', 'kind':kind, 'reason':reason, 'dd':keep(status.get('dd')),
            'peak_sol':keep(status.get('peak')), 'equity_sol':keep(status.get('equity')),
            'max_drawdown':keep(status.get('max_drawdown')), 'evaluated_at':keep(status.get('ts')),
            'status_error':status_err}

def venues(run=None):
    run = run or bounded_run
    units = {}
    try:
        out = run(['systemctl','--user','show',*VENUE_UNITS,'--property=Id,ActiveState'], timeout=4)
        for block in out.stdout.strip().split('\n\n'):
            kv = dict(l.split('=', 1) for l in block.splitlines() if '=' in l)
            if kv.get('Id') in VENUE_UNITS: units[kv['Id']] = kv.get('ActiveState') or 'unknown'
    except OSError: pass
    out = venue_state(scanner_config(run), units)
    out['units'] = units
    return out

def rh_minted(memory):
    minted, sources = {}, []
    for name, proto in (('uni_positions.jsonl','v3'), ('uni_v4_positions.jsonl','v4')):
        rows, meta = read_jsonl(memory/name); sources.append(meta)
        for r in rows:
            k = rh_key(r, proto)
            if k: minted[k] = r
            else: meta['invalid_lines'] += 1; meta['status'] = 'partial'
    return minted, sources

def rh_positions(memory, closes, now):
    """Open = minted in a position journal with no successful, non-dry-run close for the same protocol and
    tokenId. Journals, not a chain read: a position closed outside the monitor still shows here."""
    minted, sources = rh_minted(memory)
    done = {rh_key(c, 'v3') for c in closes if c.get('success') is True and not c.get('dry_run')}
    failed = {rh_key(c, 'v3'): c for c in closes if c.get('success') is not True}
    out = []
    for k, r in minted.items():
        if k in done: continue
        t = rh_time(r.get('ts')); key = r.get('key') if isinstance(r.get('key'), dict) else {}
        quote = r.get('quote') if isinstance(r.get('quote'), str) else ''
        pair = [x for x in (r.get('token0') or key.get('currency0'), r.get('token1') or key.get('currency1')) if isinstance(x, str)]
        f = failed.get(k)
        token_address = next((x for x in pair if quote and x.lower() != quote.lower()), None)
        out.append({'protocol':k[0], 'token_id':k[1], 'pool':r.get('pool'), 'strategy':r.get('strategy'),
                    'quote':r.get('quoteSymbol') or ('WETH' if r.get('wethIn') else None),
                    'token':token_address, 'token_address':token_address,
                    'tick_lower':r.get('tickLower'), 'tick_upper':r.get('tickUpper'), 'entry_tick':r.get('entryTick'),
                    'rung':r.get('rung'), 'rungs':r.get('rungs'), 'quote_in':r.get('quoteIn') or r.get('wethIn'),
                    'minted_at':t, 'age_s':now-t if t else None,
                    'last_failed_close':{'time':rh_time(f.get('ts')), 'reason':rh_redact(f.get('reason', ''))} if f else None})
    out.sort(key=lambda p: p['minted_at'] or 0, reverse=True)
    return out, sources

def rh_add(cell, measured, value):
    cell['closes'] += 1
    if measured: cell['measured'] += 1; cell['realized_quote'] = (cell['realized_quote'] or 0)+value
    else: cell['unmeasured'] += 1

def rh_closes(memory, tz='UTC', limit=200):
    """Money = realized_quote over pnl_basis == 'realized' rows of successful, non-dry-run closes, per quote asset.
    A null figure is unmeasured and counted, never 0; pnl_pct is a mark and ranks only. A row whose quote asset is
    missing or unsupported has no known unit: it lands in 'unknown', counted unmeasured, never summed."""
    rows, meta = read_jsonl(memory/'uni_closes.jsonl')
    minted, _ = rh_minted(memory)
    z = zone(tz); totals, days, table = {}, {}, []
    gas = {'gas_eth':None, 'gas_txs':0, 'metered':0, 'unmetered':0}
    skipped = {'failed':0, 'dry_run':0}
    for c in rows:
        if c.get('success') is not True: skipped['failed'] += 1; continue
        if c.get('dry_run'): skipped['dry_run'] += 1; continue
        t = rh_time(c.get('ts')); known = rh_asset(c.get('quote_symbol')); asset = known or 'unknown'; rq = c.get('realized_quote')
        measured = known is not None and c.get('pnl_basis') == 'realized' and number(rq)
        mark = c.get('pnl_basis') == 'mark' or bool(c.get('stranded') or c.get('unclaimed'))
        cell = totals.setdefault(asset, {'closes':0, 'measured':0, 'unmeasured':0, 'realized_quote':None, 'mark_flagged':0})
        rh_add(cell, measured, rq); cell['mark_flagged'] += mark
        g = rh_float(c.get('gas_eth'))
        if g is None: gas['unmetered'] += 1
        else:
            gas['metered'] += 1; gas['gas_eth'] = (gas['gas_eth'] or 0)+g
            gas['gas_txs'] += c['gas_txs'] if type(c.get('gas_txs')) is int else 0
        if t is None: meta['invalid_lines'] += 1; meta['status'] = 'partial'
        else:
            day = days.setdefault(local_day(t, z).isoformat(), {})
            rh_add(day.setdefault(asset, {'closes':0, 'measured':0, 'unmeasured':0, 'realized_quote':None}), measured, rq)
        k = rh_key(c, 'v3')
        table.append({'time':t, 'protocol':k[0] if k else None, 'token_id':k[1] if k else None, 'pool':c.get('pool'),
                      'strategy':(minted.get(k) or {}).get('strategy'), 'reason':rh_redact(c.get('reason', '')),
                      'quote':c.get('quote_symbol'), 'asset':asset, 'realized_quote':rq if measured else None,
                      'unit_unknown_value':rq if known is None and number(rq) else None,
                      'pnl_basis':c.get('pnl_basis'), 'mark_flagged':mark, 'pnl_pct':c.get('pnl_pct'),
                      'age_min':c.get('age_min'), 'gas_eth':g, 'gas_txs':c.get('gas_txs')})
    table.sort(key=lambda r: r['time'] or 0, reverse=True)
    return {'tz':tz, 'status':meta['status'] if meta['status'] != 'ok' else 'partial' if incomplete(meta) else 'ok', 'source':meta, 'totals':totals, 'gas':gas,
            'days':days, 'closes':table[:limit], 'closes_total':len(table), 'skipped':skipped,
            'basis':'Successful, non-dry-run closes from uni_closes.jsonl. Realized = realized_quote summed over pnl_basis "realized" rows, per quote asset (v3 WETH and v4 native ETH are both ETH; USDG is separate; a missing or unsupported quote asset has no known unit and is never summed). Rows without a realized figure are unmeasured and counted, never 0. pnl_pct is a mark against the marked value and only ranks.'}

def rh_month(memory, now, month, tz='UTC'):
    """One calendar month of Robinhood closes for the capital calendar, in the viewer's zone. Per local day and
    quote asset: realized_quote over pnl_basis "realized" rows of successful, non-dry-run closes (a null figure is
    unmeasured and counted, never 0; an unknown quote asset is counted, never summed), gas_eth (metered and
    unmetered closes counted apart) and closes. Month stats: volume from the minted quote-in (per asset), win rate
    on realized > 0 over measured closes, best win per asset, average hold, gas. Fees are not journaled per close.
    pnl_pct is a mark and is never summed."""
    found=MONTH_KEY.match(month or '')
    if not found: raise ValueError('month must be YYYY-MM')
    z=zone(tz); y,m=int(found.group(1)),int(found.group(2))
    start=datetime(y,m,1).date(); nxt=datetime(y+(m==12),m%12+1,1).date(); lo,hi=day_start(start,z),day_start(nxt,z)
    rows,meta=read_jsonl(memory/'uni_closes.jsonl'); minted,_=rh_minted(memory)
    first=last=None; days={}; vol={'ETH':None,'USDG':None}; vol_n=0; wins=measured_n=0; best={'ETH':None,'USDG':None}
    holds=[]; gas={'gas_eth':None,'metered':0,'unmetered':0}; n=0; unknown=0
    for c in rows:
        if c.get('success') is not True or c.get('dry_run'): continue
        t=rh_time(c.get('ts'))
        if t is None: continue
        first=t if first is None else min(first,t); last=t if last is None else max(last,t)
        if not lo<=t<hi: continue
        n+=1; day=local_day(t,z).isoformat()
        d=days.setdefault(day,{'ETH':{'closes':0,'measured':0,'unmeasured':0,'realized_quote':None},
                               'USDG':{'closes':0,'measured':0,'unmeasured':0,'realized_quote':None},
                               'unknown':0,'gas_eth':None,'gas_metered':0,'gas_unmetered':0,'positions':0})
        d['positions']+=1
        asset=rh_asset(c.get('quote_symbol')); rq=c.get('realized_quote')
        ok=asset is not None and c.get('pnl_basis')=='realized' and number(rq)
        if asset: rh_add(d[asset],ok,rq)
        else: d['unknown']+=1; unknown+=1
        if ok:
            measured_n+=1; wins+=rq>0
            if rq>0 and (best[asset] is None or rq>best[asset]): best[asset]=rq
        g=rh_float(c.get('gas_eth'))
        if g is None: d['gas_unmetered']+=1; gas['unmetered']+=1
        else:
            d['gas_metered']+=1; d['gas_eth']=(d['gas_eth'] or 0)+g; gas['metered']+=1; gas['gas_eth']=(gas['gas_eth'] or 0)+g
        r=minted.get(rh_key(c,'v3')) or {}
        q=rh_float(r.get('quoteIn') if r.get('quoteIn') is not None else r.get('wethIn'))
        if asset and q is not None: vol[asset]=(vol[asset] or 0)+q; vol_n+=1
        if number(c.get('age_min')) and c['age_min']>=0: holds.append(c['age_min'])
    today=local_day(now,z)
    return {'tz':tz,'month':month,'first_month':local_day(first,z).isoformat()[:7] if first is not None else None,
            'last_month':local_day(last,z).isoformat()[:7] if last is not None else None,
            'current_month':today.isoformat()[:7],'status':'partial' if incomplete(meta) else 'ok','source':meta,'days':days,
            'stats':{'positions':n,'unknown_unit':unknown,'volume':vol,'volume_measured':vol_n,
                     'win_rate_pct':100*wins/measured_n if measured_n else None,'realized_measured':measured_n,
                     'best_win':best,'avg_hold_min':sum(holds)/len(holds) if holds else None,'hold_measured':len(holds),
                     'gas':gas,'fees':None,'fees_note':'Fees are not journaled per Robinhood close.'},
            'basis':'Successful, non-dry-run closes in uni_closes.jsonl by close time (local day). Realized = realized_quote on '
                    'pnl_basis "realized" rows, per quote asset (ETH = v3 WETH + v4 native ETH; USDG apart). Null = unmeasured, '
                    'counted, never 0. Gas is ETH for every close. Volume = quote in of the minted position.'}

def rh_nav_total(r, asset):
    """Wallet + open-position quote for one asset, or None when any part is unmeasured. ETH = native + WETH."""
    lp=(r.get('lp_mark_quote') or {}).get(asset)
    parts=[r.get('eth'),r.get('weth'),lp] if asset=='ETH' else [r.get('usdg'),lp]
    return sum(parts) if all(number(x) for x in parts) else None

def rh_nav(memory, now, tz='UTC', days=CALENDAR_DAYS):
    """Robinhood wallet NAV from uni_nav.jsonl (azimuth-rh-nav.timer), per local day in the viewer's zone.
    Each day keeps its LAST snapshot. Totals per asset (ETH = native + WETH + open-position quote;
    USDG = USDG + open-position quote) are null when any part is unmeasured, never 0, and the assets are
    never added together. Day deltas need two consecutive measured days. Position quote is the quote put in
    at mint for positions still live on chain (a cost basis, not a price mark)."""
    rows,meta=read_jsonl(memory/'uni_nav.jsonl'); z=zone(tz)
    rows=[r for r in rows if number(r.get('ts'))]
    rows.sort(key=lambda r:r['ts'])
    if not rows:
        return {'tz':tz,'status':'missing' if meta.get('status')=='missing' else 'partial' if incomplete(meta) else 'ok','source':meta,'latest':None,'days':[],
                'basis':'No uni_nav.jsonl snapshots yet: enable azimuth-rh-nav.timer (install.sh --with-rh-nav).'}
    last={}
    for r in rows:
        if r.get('status')=='unavailable': continue
        last[local_day(r['ts'],z)]=r
    today=local_day(now,z); out=[]; prev=None
    for i in range(days-1,-1,-1):
        d=today-timedelta(days=i); r=last.get(d)
        if r is None:
            out.append({'day':d.isoformat(),'status':'no_snapshot'}); prev=None; continue
        e,u=rh_nav_total(r,'ETH'),rh_nav_total(r,'USDG')
        out.append({'day':d.isoformat(),'status':'partial_day' if d==today else r.get('status','unknown'),'ts':r['ts'],
                    'eth_total':e,'usdg_total':u,'eth':r.get('eth'),'weth':r.get('weth'),'usdg':r.get('usdg'),
                    'lp_eth':(r.get('lp_mark_quote') or {}).get('ETH'),'lp_usdg':(r.get('lp_mark_quote') or {}).get('USDG'),
                    'd_eth_total':e-prev['eth_total'] if prev and number(prev.get('eth_total')) and number(e) else None,
                    'd_usdg_total':u-prev['usdg_total'] if prev and number(prev.get('usdg_total')) and number(u) else None})
        prev=out[-1]
    lt=rows[-1]
    latest={k:lt.get(k) for k in ('ts','status','eth','weth','usdg','lp_mark_quote','lp_positions','lp_ghosts','lp_unknown_asset','lp_basis','errors')}
    latest.update(eth_total=rh_nav_total(lt,'ETH'),usdg_total=rh_nav_total(lt,'USDG'))
    return {'tz':tz,'status':'partial' if incomplete(meta) else 'ok','source':meta,'latest':latest,'days':out,'snapshots':len(rows),
            'basis':'uni_nav.jsonl, last snapshot per local day. ETH = native + WETH + quote in open positions; USDG (6-decimal '
                    'Global Dollar only) = USDG + quote in open positions. Position quote is the quote put in at mint for positions '
                    'still live on chain, a cost basis rather than a price mark. Null = unmeasured, never 0. ETH and USDG are never summed.'}

def rh_stranded(memory, minted):
    """Latest line per token wins, so a resolved line retires an earlier open one (the executors' own rule)."""
    pools = {k: r.get('pool') for k, r in minted.items()}  # (protocol, tokenId): ids collide across v3/v4
    latest, sources = {}, []
    for name, proto in (('uni_stranded.jsonl','v3'), ('uni_v4_stranded.jsonl','v4')):
        rows, meta = tail(memory/name, limit=50000, budget=4*1024*1024); sources.append(meta)
        for r in rows:
            if isinstance(r.get('token'), str): latest[(proto, r['token'].lower())] = (proto, r)
    out = [{'protocol':proto, 'token':r.get('token'), 'token_address':r.get('token'), 'symbol':r.get('symbol'), 'amount_raw':r.get('amount'),
            'token_id':r.get('tokenId'), 'pool':pools.get((proto, str(r.get('tokenId')))), 'reason':rh_redact(r.get('reason', '')),
            'time':rh_time(r.get('ts')), 'attempts':r.get('attempts'), 'next_try':rh_time(r.get('next_try')),
            'resolved':bool(r.get('resolved')), 'quote':r.get('quote_symbol'),
            # v3 sweeps write weth_out, v4 writes quote_out; the raw scalar is kept with whatever unit label exists.
            'quote_out':r.get('weth_out') if r.get('weth_out') is not None else r.get('quote_out')}
           for proto, r in latest.values()]
    out.sort(key=lambda r: r['time'] or 0, reverse=True)
    return {'open':[r for r in out if not r['resolved']], 'resolved':[r for r in out if r['resolved']][:10], 'sources':sources}

def robinhood(memory, now, run=None):
    run = run or bounded_run
    unit, modes = rh_status(run)
    logs, log_sources = [], []
    for argv, name in ((['journalctl','--user','-u',RH_UNIT,'-n',str(RH_LOG_CAP),'-o','json','--output-fields=MESSAGE','--no-pager'], RH_UNIT),
                       (['journalctl','--user','-u','azimuth.service','--since','-48h','--grep','(?i)\\[rh-|robinhood','-n',str(RH_LOG_CAP),'-o','json','--output-fields=MESSAGE','--no-pager'], 'azimuth.service')):
        rows, meta = rh_journal(argv, name, run); logs += rows; log_sources.append(meta)
    logs.sort(key=lambda r: r['time'] or 0, reverse=True)
    closes, closes_meta = read_jsonl(memory/'uni_closes.jsonl')
    positions, position_sources = rh_positions(memory, closes, now)
    minted, _ = rh_minted(memory)
    return {'unit':unit, 'monitor_active':unit.get('ActiveState') == 'active', 'modes':modes,
            'logs':logs[:RH_LOG_CAP], 'log_sources':log_sources,
            'log_scope':'Last %d lines of %s, plus Robinhood lines of azimuth.service from the last 48 hours. URLs, secret-like NAME=value pairs and 64-hex strings are masked.' % (RH_LOG_CAP, RH_UNIT),
            'positions':positions, 'position_sources':position_sources+[closes_meta],
            'position_scope':'Open per the journals: minted with no successful close recorded. Not a chain read.',
            'stranded':rh_stranded(memory, minted)}

def panel(call, *args):
    """Malformed evidence in one new panel cannot freeze unrelated collections."""
    try: return call(*args)
    except Exception as error: return {'status':'unavailable','collection_error':'Panel evidence could not be read: '+type(error).__name__}

def cutover(since, now): return float(since) if since and float(since)>0 else now-7*86400  # 0/absent = the last 7 days

def daily(profile, since, zones, now=None):
    """Day-bucketed panels, once per requested IANA zone."""
    now=now or time.time(); memory=profile/'memories'; since=cutover(since,now)
    by_tz={}
    for tz in zones:
        z={'north_star':panel(north_star,memory,now,CALENDAR_DAYS,tz),'realized':panel(realized_by_mode,memory,since,tz),'robinhood':panel(rh_closes,memory,tz),'rh_nav':panel(rh_nav,memory,now,tz),'growth':panel(growth_today,memory,now,tz)}
        z['venue_today']=panel(venue_today,z,now,tz)
        by_tz[tz]=z
    return {'collected_at':now,'by_tz':by_tz}

def venue_today(z, now, tz):
    """Today's realized money per venue for the header, taken from panels already built for this zone.
    Solana: realized_lp of today's growth panel (the arbiter). Robinhood: realized_quote per asset of today's closes.
    Null = unmeasured, never 0; ETH and USDG are never summed."""
    day=local_day(now,zone(tz)).isoformat()
    g=z.get('growth') or {}
    lp=next((c.get('sol') for c in g.get('components') or [] if c.get('component')=='realized_lp'),None) if g.get('day')==day else None
    rd=((z.get('robinhood') or {}).get('days') or {}).get(day) or {}
    rh={a:{'realized':(rd.get(a) or {}).get('realized_quote'),'closes':(rd.get(a) or {}).get('closes',0)} for a in ('ETH','USDG')}
    return {'day':day,'solana':{'realized_sol':lp if number(lp) else None},'robinhood':rh}

def recent_entries(folder, limit=100):
    """Newest `limit` *.json entry files by mtime. scandir reuses the directory read for the stat,
    where glob + Path.stat paid a lookup per file (~1.4k files) every refresh."""
    found=[]
    try:
        with os.scandir(folder) as it:
            for e in it:
                if not e.name.endswith('.json'): continue
                try: found.append((e.stat().st_mtime,Path(e.path)))
                except OSError: pass  # vanished or dangling entry: skip it, keep the rest
    except OSError: return []
    found.sort(key=lambda x:x[0],reverse=True)
    return [p for _,p in found[:limit]]

# Slow panels: day-scale or 48h-scale evidence (day calendars, the 14-day NAV bridge, the rent
# journal, Robinhood unit journals). They cost most of a refresh (~0.8s per viewer zone for the
# calendar on a ~200MB dlmm_nav.jsonl, ~2.5s of journalctl --grep) and need no minute freshness,
# so the server refreshes them on a longer period than the fast panels and merges the two.
SLOW_KEYS=('by_tz','nav_bridge','live','robinhood','experiments')

def slow_panels(profile, since=None, zones=('UTC',), now=None):
    now=now or time.time(); memory=profile/'memories'; since=cutover(since,now)
    return {'collected_at':now,**daily(profile,since,zones,now),'nav_bridge':panel(nav_bridge,memory,now),
            'live':{'dust':panel(dust_ledger,memory,since)},'robinhood':panel(robinhood,memory,now),
            'experiments':panel(experiments,profile,since,now)}

def collect(profile, state, since=None, zones=('UTC',)):
    """Full snapshot: fast panels plus slow panels, in one process (the reference output)."""
    now=time.time()
    out=fast_panels(profile,state,since,now)
    slow=slow_panels(profile,since,zones,now)
    # Same key order as before the split, so the serialized snapshot is byte-identical.
    return scrub({'collected_at':now,'by_tz':slow['by_tz'],'nav_bridge':slow['nav_bridge'],'live':slow['live'],
                  'robinhood':slow['robinhood'],'experiments':slow['experiments'],**out})

def fast_panels(profile, state, since=None, now=None):
    now=now or time.time();memory=profile/'memories';sources=[];events=[]
    since=cutover(since,now)
    nav,meta=tail(memory/'dlmm_nav.jsonl',1);sources.append(meta)
    for filename,stage,root in [
        ('solana_deliveries.jsonl','AI / fallback',state),('solana_rejects.jsonl','gate',state),
        ('dlmm_transactions.jsonl','transaction',memory),('dlmm_transaction_facts.jsonl','transaction',memory),('dlmm_wallet_transactions.jsonl','transaction',memory),('dlmm_closes.jsonl','exit',memory),
        ('dlmm_report_guard.jsonl','AI / fallback',memory),('dlmm_root_decisions.jsonl','gate',memory),('dlmm_recenter_decisions.jsonl','gate',memory),
        ('dlmm_rent_history.jsonl','refund',memory),('dlmm_realized.jsonl','settlement',memory)]:
        rows,meta=tail(root/filename);sources.append(meta)
        for i,row in enumerate(rows):
            kind=row.get('kind','')
            actual={'deploy':'deploy','open':'deploy','close':'exit','swap':'swap','rent_refund':'refund','rent_reclaim':'refund'}.get(kind,stage)
            if row.get('stage')=='prepared': actual='candidate'
            evidence=select(row,'ts observed_at closed_at fetched_at delivery_id id entry_id root_chain_id position pool mode stage kind signature refund_signature account http_status reason gate allow status landed failed slot block_time fee_lamports event_position classification complete dry_run session_id receipt_count route fallback_reason lp_pnl_sol settled_cash_pnl_sol net_pnl_sol accounting_status realized_sol pnl_sol pnl_basis pnl_currency wallet_delta_lamports network_fee_lamports token_deltas_raw error')
            # Close-journal figures are marks read one tick before the close; the arbiter is
            # dlmm_realized.jsonl. Older rows carry no basis field, so label them, never imply cash.
            if filename=='dlmm_closes.jsonl' and evidence.get('pnl_sol') is not None and not evidence.get('pnl_basis'):
                evidence['pnl_basis']='mark_unlabeled'
            if isinstance(row.get('candidate'),dict): evidence['candidate']=select(row['candidate'],'pool name base_symbol base_mint mode')
            if isinstance(row.get('signal'),dict):
                evidence['candidates']=[select(c,'pool name base_symbol base_mint mode') for c in row['signal'].get('payload',[]) if isinstance(c,dict)]
            # Nested economic evidence is already produced by the accounting pipeline.
            for key in ('chain','evidence'):
                if isinstance(row.get(key),dict): evidence[key]=row[key]
            events.append({'stage':actual,'time':event_time(row), 'source':str(root/filename),'source_tail_index':i,'evidence':evidence,'note':'Submission recorded before broadcast; inspect matching transaction facts for confirmation.' if filename=='dlmm_transactions.jsonl' else ''})
    hermes={'profile':profile.name,'config_status':'missing','sessions':[],'session_note':'An open session row is not proof that a process is alive. No messages or prompts are read.'}
    try:
        import yaml
        try: cfg=yaml.safe_load(read_regular(profile/'config.yaml', 1024*1024)) or {}
        except yaml.YAMLError as err: raise ValueError('invalid config') from err
        if not isinstance(cfg,dict): raise ValueError('invalid config')
        model=cfg.get('model',{})
        if isinstance(model,dict): model={k:v for k,v in model.items() if k in ('default','provider','api_mode') and isinstance(v,(str,int,bool))}
        hermes.update(config_status='read',model=select(model,'default provider api_mode') if isinstance(model,dict) else model,
                      fallback_providers=[select(x,'provider model') for x in cfg.get('fallback_providers',[]) if isinstance(x,dict)],
                      skills=sorted(p.parent.name for p in (profile/'skills').glob('**/SKILL.md'))[:100],
                      bot={'configured':'telegram' in (cfg.get('platforms') or {}), 'live_delivery':'unknown'},
                      provider_state='configuration only; no provider probe',webhook_state='see persisted deliveries; HTTP 202 is acceptance only')
    except (OSError,ValueError,ImportError): hermes['config_status']='unavailable'
    try:
        with sqlite3.connect('file:'+str(profile/'state.db')+'?mode=ro',uri=True,timeout=1) as db:
            db.row_factory=sqlite3.Row
            session_rows=[dict(r) for r in db.execute('SELECT id, source, model, started_at, ended_at, end_reason, message_count, tool_call_count, chat_id FROM sessions ORDER BY started_at DESC LIMIT 40')]
            hermes['sessions']=[{k:v for k,v in row.items() if k!='chat_id'} for row in session_rows]
            prepared={e['evidence'].get('delivery_id'):e for e in events if e['evidence'].get('stage')=='prepared'}
            for ident,event in prepared.items():
                identity=json.dumps([profile.name,'dlmm-signal',ident],ensure_ascii=False,separators=(',',':')).encode()
                names=['webhook:dlmm-signal:'+ident,'webhook:v2:'+base64.urlsafe_b64encode(identity).decode().rstrip('=')]
                matches=[r for r in session_rows if r['source']=='webhook' and r['chat_id'] in names]
                if matches:
                    evidence={'delivery_id':ident,'execution_verified':False,'session_state':'ambiguous' if len(matches)>1 else 'ended_execution_unverified' if matches[0]['ended_at'] else 'no_end_recorded_liveness_unknown'}
                    if len(matches)==1: evidence['session_id']=matches[0]['id']
                    events.append({'stage':'AI / fallback','time':event['time'],'source':str(profile/'state.db'),'evidence':evidence})
    except sqlite3.Error: hermes['sessions_status']='unavailable'
    units=unit_list()
    services=[]
    try:
        result=subprocess.run(['systemctl','--user','show',*units,'--property=Id,LoadState,ActiveState,SubState,Result,ExecMainStatus,ActiveEnterTimestamp,InactiveEnterTimestamp,NextElapseUSecRealtime'],capture_output=True,text=True,timeout=4)
        for block in result.stdout.strip().split('\n\n'):
            services.append(dict(line.split('=',1) for line in block.splitlines() if '=' in line))
    except (OSError,subprocess.TimeoutExpired):services=[{'status':'unavailable'}]
    # Only structured route markers from the scanner unit, never Hermes message contents.
    try:
        route_log=subprocess.run(['journalctl','--user','-u','azimuth.service','--since','48 hours ago','-n','100','--grep=entry_route=','-o','json','--no-pager'],capture_output=True,text=True,timeout=3)
        for line in route_log.stdout.splitlines():
            try: log=json.loads(line)
            except ValueError: continue
            match=re.search(r'scanner\[([a-z]+)\]: entry_route=(hermes_ai|deterministic_fallback)(?: reason=([a-z_]+))?',log.get('MESSAGE',''))
            if match:
                events.append({'stage':'AI / fallback','time':int(log.get('__REALTIME_TIMESTAMP',0))/1e6,'source':'journalctl --user -u azimuth.service; last 100 route markers / 48 hours', 'evidence':{'mode':match[1],'route':match[2],'fallback_reason':match[3], 'execution_verified':False},'note':'Route observation only; no candidate or execution correlation is implied.'})
    except (OSError,subprocess.TimeoutExpired): pass
    # Entry files supply explicit entry -> root -> position links; never infer links by time.
    for path in recent_entries(memory/'dlmm_entries'):
        try:
            row=read_json(path)
            evidence=select(row,'entry_id root_chain_id position pool signature ts created_at mode status base_mint base_symbol size_sol strategy')
            evidence['deployed_at']=row.get('deployed_at')
            events.append({'stage':'deploy','time':event_time(row), 'source':str(path),'evidence':evidence,'note':'Entry metadata alone does not prove a landed transaction.'})
        except (OSError,ValueError): pass
    hermes['gateway'] = next((s for s in services if s.get('Id')=='hermes-gateway.service'), {'ActiveState':'unknown'})
    events.sort(key=lambda e:e.get('time') or 0,reverse=True)
    return {'nav':nav[-1] if nav else {},'journal':events,'sources':sources,'hermes':hermes,'services':services,'venues':panel(venues),'risk':panel(risk_guard)}

# Agent brief: one compact, read-only status read for an orchestrating agent (CLI `brief` and /api/agent/brief).
# Every figure keeps its basis; marks are labeled as marks and a missing source is reported, never zero.
CORE_UNITS=('azimuth.service','azimuth-sol-monitor.service','hermes-gateway.service','azimuth-dashboard.service')
BRIEF_DISK_MIN_PCT=15
BRIEF_MEM_MIN_MB=1200
BRIEF_DEPLOY_GAP_S=12*3600
BRIEF_TICK_STALE_S=120
# The unattended `alerts` command pages a phone, so its memory floor is the OOM-risk line, not the
# 1200 MB "wait before a heavy step" line the brief shows an agent.
ALERT_MEM_MIN_MB=800
RENT_UNIT='azimuth-sol-rent.service'
# Executor markers: a signed submission (or a settlement) still waiting on reconciliation. They block
# rent recovery and legacy-bag sales while live, so one that outlives 2h needs an operator.
MARKER_DIRS=('dlmm_pending_swaps','dlmm_pending_deploys','dlmm_pending_rent','dlmm_pending_closes','dlmm_settlements')
MARKER_STALE_S=2*3600
# A settlement marker that holds every new entry for this long pages (a 2026-11-07 dust proof held them for over a day).
SETTLEMENT_BLOCK_ALERT_S=30*60
PENDING_DEPLOY_BLOCK_ALERT_S=30*60   # an unreadable deploy reservation refuses every entry (executor deployPosition)
WALLET_FLOOR_ALERT_S=2*3600          # pipeline wallet-floor refusals (memories/dlmm_capacity_skips.jsonl) this long
WALLET_FLOOR_GAP_S=30*60             # a quieter gap than this ends a refusal streak

def reservation_unreadable(q):
    """Mirror of the executor's deploy gate: a reservation with no usable expiry blocks every entry."""
    v=q.get('lastValidBlockHeight') if isinstance(q,dict) else None
    return not (isinstance(v,int) and not isinstance(v,bool))

WALLET_SKIP_REASONS=('wallet_floor','ticket_below_minimum','insufficient_balance')
SLOTS_PHANTOM_ALERT_S=2*3600

def slots_phantom_block(memory, now):
    """Slot-cap refusals where Redis said the mode was full but the portfolio API listed fewer of those
    positions (dlmm_pipeline journal_slots_full): a phantom holding a slot. The current run of such rows,
    newest backwards, broken by a gap over WALLET_FLOOR_GAP_S or by a row the API agreed with. None when
    there is no run or its newest row is older than that gap; rows without an API count are no evidence."""
    rows,_=tail(memory/'dlmm_capacity_skips.jsonl',limit=20000,budget=2*1024*1024)
    def as_int(v): return v if isinstance(v,int) and not isinstance(v,bool) else None
    rows=sorted((r for r in rows if r.get('source')=='pipeline' and r.get('reason')=='slots_full' and number(r.get('ts'))
                 and r['ts']<=now and as_int(r.get('api_count')) is not None and as_int(r.get('redis_count')) is not None),
                key=lambda r:r['ts'])
    if not rows or now-rows[-1]['ts']>WALLET_FLOOR_GAP_S: return None
    phantom=lambda r: r['api_count']<r['redis_count']
    if not phantom(rows[-1]): return None
    start=rows[-1]['ts']; prev=start
    for r in reversed(rows[:-1]):
        if prev-r['ts']>WALLET_FLOOR_GAP_S or not phantom(r): break
        start=prev=r['ts']
    last=rows[-1]
    return {'since':start,'age_s':round(now-start),'mode':last.get('mode'),'redis_count':last['redis_count'],
            'api_count':last['api_count'],'cap':last.get('cap')}

AI_VERDICT_FRESH_S=2*3600

def ai_route_verdict(memory, now):
    """The AI route health probe's last verdict (dlmm_ai_turns.py, memories/dlmm_ai_route_verdict.json)
    when it is fresh, else None. wallet_refusal means most agent turns ended in a wallet-level refusal:
    the route is not at fault and rerouting would not help, so entries are starved by the wallet."""
    try: v=read_json(memory/'dlmm_ai_route_verdict.json')
    except (OSError,ValueError): return None
    if not isinstance(v,dict) or not number(v.get('ts')) or now-v['ts']>AI_VERDICT_FRESH_S: return None
    return {k:v.get(k) for k in ('ts','state','turns','ai_faults','wallet_faults','wallet_refusal','cooloff_until')}

def wallet_floor_block(memory, now):
    """The current streak of pipeline wallet-level refusals, if it is still running (last row within
    WALLET_FLOOR_GAP_S) and no deploy was submitted since it began. None when there is no streak."""
    rows,_=tail(memory/'dlmm_capacity_skips.jsonl',limit=20000,budget=2*1024*1024)
    rows=sorted((r for r in rows if r.get('source')=='pipeline' and r.get('reason') in WALLET_SKIP_REASONS
                 and number(r.get('ts')) and r['ts']<=now),key=lambda r:r['ts'])
    deployed=last_deploy_ts(memory)
    if deployed is not None: rows=[r for r in rows if r['ts']>deployed]
    if not rows or now-rows[-1]['ts']>WALLET_FLOOR_GAP_S: return None
    start=rows[-1]['ts']
    for r in reversed(rows[:-1]):
        if start-r['ts']>WALLET_FLOOR_GAP_S: break
        start=r['ts']
    last=rows[-1]
    return {'since':start,'age_s':round(now-start),'refusals':sum(1 for r in rows if r['ts']>=start),'reason':last.get('reason'),
            'balance_sol':last.get('balance_sol') if number(last.get('balance_sol')) else None,
            'floor_sol':last.get('floor_sol') if number(last.get('floor_sol')) else None}
SETTLEMENT_UNPROVEN_VALUE_MAX_AGE_S=2*3600
SETTLEMENT_UNPROVEN_VALUE_FLOOR_BPS=100
DEFAULT_MINIMUM_ENTRY_LAMPORTS=100000000

def settlement_blocks_entry(item, now, minimum_entry_lamports):
    """Mirror of dlmm_executor.js settlementBlocksEntry: does this marker refuse every deploy?"""
    if not isinstance(item,dict) or item.get('state')!='deferred': return True
    if item.get('reason') in ('swap_no_route','net_recovery_below_floor'): return False
    if item.get('reason')!='settlement_inventory_unproven': return True
    value=item.get('remaining_value_lamports'); at=item.get('valued_at')
    fresh=number(at) and at<=now and now-at<=SETTLEMENT_UNPROVEN_VALUE_MAX_AGE_S
    if item.get('value_verdict')=='no_route': return not fresh
    if not isinstance(value,str) or not value.isdigit() or not fresh: return True
    return int(value)*10000>minimum_entry_lamports*SETTLEMENT_UNPROVEN_VALUE_FLOOR_BPS

def _minimum_entry_lamports(memory):
    try: policy=read_json(memory.parent/'skills'/'solana-dlmm'/'scripts'/'dlmm_cash_policy.json')
    except (OSError,ValueError): policy=None
    v=policy.get('minimum_entry_lamports') if isinstance(policy,dict) else None
    return v if isinstance(v,int) and not isinstance(v,bool) and v>0 else DEFAULT_MINIMUM_ENTRY_LAMPORTS
FUNNEL_GREP=r'SIGNAL batch sent|entry_route=|rejected on audit|re-entry cooldown|lone candidate|direct deploy done'

def _journal(run, unit, extra, cap=2*1024*1024, timeout=5):
    """MESSAGE lines of one user unit, newest last; status says whether the read was complete."""
    argv=['journalctl','--user','-u',unit,*extra,'-o','json','--output-fields=MESSAGE','--no-pager']
    try: out=run(argv,timeout=timeout,cap=cap)
    except OSError: return [],'unavailable'
    status=getattr(out,'capture_status','ok')
    # journalctl exits 1 when --grep matches nothing; that is an empty, complete read.
    if status=='ok' and out.returncode not in (0,1): status='unavailable'
    # Observed newest-first with --grep; never trust output order, sort on the journal's own timestamp.
    return sorted(rh_messages(out.stdout),key=lambda m:m[0] or 0),status

def brief_wallet(memory, now, tz):
    ns=north_star(memory,now,14,tz)
    days=[{k:d.get(k) for k in ('day','status','native_sol','cash_sol','known_sol','refundable_rent_sol','d_cash_sol','d_known_sol','d_external_sol')} for d in ns['days']]
    latest=next((d for d in reversed(ns['days']) if number(d.get('native_sol'))),{})
    measured=[d['d_known_sol'] for d in days if number(d.get('d_known_sol'))]
    return {'tz':tz,'status':ns['status'],'as_of':latest.get('ts'),
            'native_sol':latest.get('native_sol'),'cash_sol':latest.get('cash_sol'),'known_sol':latest.get('known_sol'),
            'refundable_rent_sol':latest.get('refundable_rent_sol'),'wallet_history_complete':latest.get('wallet_history_complete'),
            'd_known_measured_sum_sol':sum(measured) if measured else None,'d_known_measured_days':len(measured),'days':days,
            'basis':'dlmm_nav.jsonl, last snapshot per day in '+tz+' (same rows as the capital north star). known = native + SPL mark + LP mark + rent; cash omits SPL marks. External flows are not netted out.'}

def brief_positions(run, now):
    """Open positions from the exit monitor's own latest MONITOR_REPORT. A newer
    "0 position(s) found on-chain" line means the report is stale and nothing is open."""
    msgs,status=_journal(run,'azimuth-sol-monitor.service',['--since','@%d'%int(now-900),'--grep',r'^MONITOR_REPORT:|position\(s\) found on-chain','-n','400'])
    report=count=None
    for t,m in msgs:
        if m.startswith('MONITOR_REPORT:'): report=(t,m)
        else:
            found=re.search(r'(\d+) position\(s\) found on-chain',m)
            if found: count=(t,int(found[1]))
    out={'status':status,'report_at':report[0] if report else None,'onchain_count':count[1] if count else None,'positions':[],
         'basis':'Exit-monitor MONITOR_REPORT (last 15 min). pnl is a Meteora portfolio MARK, never realized money.'}
    if count and count[1]==0 and (not report or (report[0] or 0)<=(count[0] or 0)):
        return out
    if not report:
        if status=='ok': out['status']='no_report'
        return out
    try: rows=json.loads(report[1][len('MONITOR_REPORT:'):]).get('positions') or []
    except (ValueError,AttributeError): out['status']='invalid_report'; return out
    for p in rows:
        if not isinstance(p,dict): continue
        out['positions'].append({k:p.get(k) for k in ('position','pair','mode','age_minutes','pnl_pct','pnl_sol','in_range','oor_minutes','size_sol','unclaimed_fees_sol','triggered_rules')})
    return out

def brief_closes(memory, now, hours, n):
    closes,cmeta=read_jsonl(memory/'dlmm_closes.jsonl')
    real,rmeta=read_jsonl(memory/'dlmm_realized.jsonl')
    realized=keyed(real,'position',rmeta)
    last={}
    for r in closes:
        if r.get('event') not in (None,'exit') or not identifier(r.get('position')) or not number(r.get('ts')): continue
        last[r['position']]=r
    rows=sorted(last.values(),key=lambda r:r['ts'],reverse=True)
    def item(r):
        z=realized.get(r['position'])
        rz=z.get('realized_sol') if z else None
        return {'ts':r['ts'],'pair':r.get('pair'),'mode':r.get('mode'),'reason':redact_text(str(r.get('reason') or ''))[:90],
                'hold_min':r.get('age_min'),'realized_sol':rz if number(rz) else None,
                # Not the close journal's pnl_basis: that one labels a mark. This one says whether money was measured.
                'pnl_basis':'realized' if number(rz) else 'unmeasured' if z else 'not_reconciled','position':r['position']}
    window=[item(r) for r in rows if r['ts']>=now-hours*3600]
    measured=[c['realized_sol'] for c in window if number(c['realized_sol'])]
    return {'status':'partial' if incomplete(cmeta) or incomplete(rmeta) else 'ok','recent':[item(r) for r in rows[:n]],
            'window_closes':len(window),'window_measured':len(measured),'window_realized_sol':sum(measured) if measured else None,
            'basis':'Last close row per position in dlmm_closes.jsonl joined to dlmm_realized.jsonl on position. realized_sol is the arbiter; pnl_sol (a mark) is never shown as money. not_reconciled = no realized row yet.'}

def _shape(text):
    return re.sub(r'\s+',' ',re.sub(r'\d+(?:\.\d+)?','N',text)).strip()[:80]

def brief_funnel(memory, run, now, hours):
    cut=now-hours*3600
    msgs,status=_journal(run,'azimuth.service',['--since','@%d'%int(cut),'--grep',FUNNEL_GREP,'-n','20000'],cap=8*1024*1024,timeout=8)
    f={'hours':hours,'status':status,'batches':0,'batch_pools':0,'routes':{},'daemon_rejects':{},'direct_deploy':{'deployed':0,'not_deployed':0},
       'pipeline_rejects':{},'deploys':0,'last_deploy_ts':None}
    def add(d,k): d[k]=d.get(k,0)+1
    for _,m in msgs:
        if (b:=re.search(r'SIGNAL batch sent (\d+) pools',m)): f['batches']+=1; f['batch_pools']+=int(b[1])
        elif (r:=re.search(r'entry_route=([a-z_]+)(?: reason=([a-z_]+))?',m)): add(f['routes'],r[1]+(':'+r[2] if r[2] else ''))
        elif (a:=re.search(r'rejected on audit: (.*)$',m)): add(f['daemon_rejects'],'audit: '+_shape(a[1]))
        elif 're-entry cooldown' in m: add(f['daemon_rejects'],'re-entry cooldown')
        elif 'lone candidate' in m: add(f['daemon_rejects'],'lone candidate held back')
        elif (d:=re.search(r'direct deploy done \(deployed=(true|false)\)',m)): f['direct_deploy']['deployed' if d[1]=='true' else 'not_deployed']+=1
    rej,rmeta=tail(memory/'dlmm_pipeline_rejects.jsonl',limit=20000,budget=4*1024*1024)
    for r in rej:
        if number(r.get('ts')) and r['ts']>=cut: add(f['pipeline_rejects'],str(r.get('gate') or 'unknown')[:60])
    txs,tmeta=tail(memory/'dlmm_transactions.jsonl',limit=100000,budget=4*1024*1024)
    for r in txs:
        if r.get('kind')!='deploy' or not number(r.get('ts')): continue
        if r['ts']>=cut: f['deploys']+=1
        if f['last_deploy_ts'] is None or r['ts']>f['last_deploy_ts']: f['last_deploy_ts']=r['ts']
    f['sources']={'pipeline_rejects':rmeta.get('status'),'transactions':tmeta.get('status')}
    f['basis']=('Batches/routes/daemon rejects: azimuth.service journal markers. Pipeline rejects: dlmm_pipeline_rejects.jsonl gate. '
                'Deploys: submitted deploy transactions in dlmm_transactions.jsonl (recorded before broadcast, not chain-confirmed).')
    return f

# Entry funnel panel. The default start is the score-gate change this panel was built to watch;
# brief/--funnel-since moves it. Constants below mirror dlmm_pipeline.py (compute_deploy_amount,
# risk_scaled_ticket, BATCH_CONVICTION_FLOOR, CONVICTION_SIZING_FLOOR); test_collect.py pins the parity.
# Pulse's gate floor is 0 since gate relax step 1, but its ticket still risk-scales from 30.
FUNNEL_SINCE_DEFAULT=1793890800  # 2026-11-05T15:00:00Z
CONVICTION_FLOOR={'casual':30.0,'multiday':12.0,'turnover':30.0,'pulse':0.0}
CONVICTION_SIZING_FLOOR={**CONVICTION_FLOOR,'pulse':30.0}
SCORE_BANDS=(('<50',None,50.0),('50-70',50.0,70.0),('>=70',70.0,None))
ENTRY_GREP=FUNNEL_GREP+r'|Batch reject .* conviction score'
CASH_POLICY_PATH='skills/solana-dlmm/scripts/dlmm_cash_policy.json'

def ticket_ceiling(policy):
    """max_ticket_sol() from dlmm_pipeline.py: PULSE_MAX_TICKET_SOL, default 5.0, never below the minimum."""
    value=5.0
    raw=os.environ.get('PULSE_MAX_TICKET_SOL')
    if raw is not None and raw.strip():
        try: parsed=float(raw)
        except ValueError: parsed=None
        if parsed is not None and math.isfinite(parsed) and parsed>0: value=parsed
    return max(value,policy['minimum_entry_lamports']/1e9)

def deploy_ticket(wallet_sol, policy):
    """compute_deploy_amount(native) from dlmm_pipeline.py, same policy file and ticket ceiling."""
    reserve=policy['native_reserve_lamports']/1e9; minimum=policy['minimum_entry_lamports']/1e9
    if wallet_sol<sum(policy[k] for k in ('native_reserve_lamports','entry_rent_allowance_lamports','minimum_entry_lamports'))/1e9: return 0.0
    dynamic=max(0.0,wallet_sol-reserve)*0.45
    if dynamic<0.3: return minimum
    return round(min(ticket_ceiling(policy),dynamic),2)

def risk_ticket(base, score, floor, minimum):
    """risk_scaled_ticket from dlmm_pipeline.py: the ticket a pick of this score is sized to (0 = refused)."""
    mult=0.5+0.5*max(0.0,min(1.0,(float(score)-floor)/40.0))
    amount=round(base*mult,2) if mult<1.0 else base
    return amount if amount>=minimum else 0.0

def min_clearing_score(base, floor, minimum, anchor=None):
    """Lowest score (0.1 steps) that passes the conviction floor AND sizes to at least the minimum ticket.
    `anchor` is the floor the ticket risk-scales from (default: the gate floor)."""
    if not number(base) or base<minimum or base<=0: return None
    anchor=floor if anchor is None else anchor
    for i in range(401+max(0,int((anchor-floor)*10))):
        s=floor+i/10
        if risk_ticket(base,s,anchor,minimum)>=minimum: return round(s,1)
    return None

def score_band(score):
    if not number(score): return 'unscored'
    return next(label for label,lo,hi in SCORE_BANDS if (lo is None or score>=lo) and (hi is None or score<hi))

def _verdicts(memory, cut):
    """position -> True/False from the pipeline's verification rows and the report guard's receipts."""
    out={}; status={}
    rows,meta=tail(memory/'dlmm_deploy_verifications.jsonl',limit=20000,budget=2*1024*1024); status['verifications']=meta.get('status')
    for r in rows:
        if number(r.get('ts')) and r['ts']>=cut-3600 and identifier(r.get('position')) and isinstance(r.get('verified'),bool):
            out[r['position']]=out.get(r['position'],False) or r['verified']
    guard,gmeta=tail(memory/'dlmm_report_guard.jsonl',limit=20000,budget=4*1024*1024); status['report_guard']=gmeta.get('status')
    for g in guard:
        if not number(g.get('ts')) or g['ts']<cut-3600: continue
        for e in g.get('executions') or []:
            if isinstance(e,dict) and identifier(e.get('position')) and not e.get('dry_run') and isinstance(e.get('execution_verified'),bool):
                out[e['position']]=out.get(e['position'],False) or e['execution_verified']
    return out,status

def entry_funnel(profile, run, now, since=None, native_sol=None, native_as_of=None):
    """Last 24h and 1h of the entry funnel, the live base ticket and score cutoff, and realized SOL by score band."""
    memory=profile/'memories'; since=float(since) if number(since) and since>0 else FUNNEL_SINCE_DEFAULT
    cut=now-86400
    msgs,jstatus=_journal(run,'azimuth.service',['--since','@%d'%int(cut),'--grep',ENTRY_GREP,'-n','20000'],cap=8*1024*1024,timeout=8)
    rej,rmeta=tail(memory/'dlmm_pipeline_rejects.jsonl',limit=20000,budget=4*1024*1024)
    txs,tmeta=tail(memory/'dlmm_transactions.jsonl',limit=100000,budget=4*1024*1024)
    verdict,vstatus=_verdicts(memory,cut)
    def window(hours):
        lo=now-hours*3600
        w={'hours':hours,'batches':0,'batch_pools':0,'routes':{'hermes_ai':0,'deterministic_fallback':0},'fallback_reasons':{},
           'deploys':{'total':0,'verified':0,'unverified':0,'unknown':0},'rejects':{}}
        journal_conviction=0
        for t,m in msgs:
            if not number(t) or t<lo: continue
            if (b:=re.search(r'SIGNAL batch sent (\d+) pools',m)): w['batches']+=1; w['batch_pools']+=int(b[1])
            elif (r:=re.search(r'entry_route=([a-z_]+)(?: reason=([a-z_]+))?',m)):
                w['routes'][r[1]]=w['routes'].get(r[1],0)+1
                if r[2]: w['fallback_reasons'][r[2]]=w['fallback_reasons'].get(r[2],0)+1
            elif re.search(r'Batch reject .* conviction score',m): journal_conviction+=1
        for r in rej:
            if number(r.get('ts')) and r['ts']>=lo: g=str(r.get('gate') or 'unknown')[:60]; w['rejects'][g]=w['rejects'].get(g,0)+1
        # The pipeline journals conviction_floor rows only since this panel; the azimuth journal carries the
        # direct route's "Batch reject" lines. Both see the same rejects, so take the larger, never the sum.
        if journal_conviction>w['rejects'].get('conviction_floor',0): w['rejects']['conviction_floor']=journal_conviction
        seen=set()
        for r in txs:
            if r.get('kind')!='deploy' or not number(r.get('ts')) or r['ts']<lo: continue
            p=r.get('position'); key=p if identifier(p) else ('tx',r.get('signature'),r['ts'])
            if key in seen: continue
            seen.add(key); w['deploys']['total']+=1
            v=verdict.get(p) if identifier(p) else None
            w['deploys']['verified' if v is True else 'unverified' if v is False else 'unknown']+=1
        return w
    out={'status':'partial' if jstatus!='ok' or incomplete(rmeta) or incomplete(tmeta) else 'ok','journal':jstatus,
         'windows':[window(24),window(1)],'sources':{'pipeline_rejects':rmeta.get('status'),'transactions':tmeta.get('status'),**vstatus}}
    # Live base ticket and the score that clears the minimum entry after risk scaling.
    ticket={'native_sol':native_sol,'native_as_of':native_as_of,'base_ticket_sol':None,'minimum_entry_sol':None,'min_score':{},'status':'ok'}
    try:
        policy=read_json(profile/CASH_POLICY_PATH)
        ticket['minimum_entry_sol']=policy['minimum_entry_lamports']/1e9
        if number(native_sol):
            ticket['base_ticket_sol']=deploy_ticket(native_sol,policy)
            for mode,floor in sorted(CONVICTION_FLOOR.items()):
                ticket['min_score'][mode]={'floor':floor,'min_score':min_clearing_score(ticket['base_ticket_sol'],floor,ticket['minimum_entry_sol'],
                                                                                         CONVICTION_SIZING_FLOOR[mode])}
        else: ticket['status']='no_native_balance'
    except (OSError,ValueError,KeyError,TypeError): ticket['status']='no_cash_policy'
    ticket['basis']=('compute_deploy_amount(latest dlmm_nav native_sol) with the profile cash policy; min_score = lowest score that passes '
                     'the mode conviction floor and still risk-scales to >= minimum entry. null = no score can (base below minimum).')
    out['ticket']=ticket
    # Realized SOL by entry score band for positions deployed since `since`.
    bands={label:{'n':0,'measured':0,'pending':0,'sum_sol':None,'mean_sol':None} for label in [b[0] for b in SCORE_BANDS]+['unscored']}
    real,zmeta=read_jsonl(memory/'dlmm_realized.jsonl'); realized=keyed(real,'position',zmeta)
    try: names=[e for e in os.scandir(memory/'dlmm_entries') if e.name.endswith('.json') and e.stat().st_mtime>=since-3600]
    except OSError: names=[]
    for e in names:
        row=read_entry(memory,e.name[:-5])
        if not row or not number(row.get('deployed_at')) or row['deployed_at']<since or row['deployed_at']>now: continue
        rs=row.get('risk_sizing') if isinstance(row.get('risk_sizing'),dict) else {}
        cell=bands[score_band(rs.get('adjusted_score'))]; cell['n']+=1
        z=realized.get(row.get('position') or e.name[:-5]); v=z.get('realized_sol') if z else None
        if number(v): cell['measured']+=1; cell['sum_sol']=(cell['sum_sol'] or 0)+v
        else: cell['pending']+=1
    for cell in bands.values(): cell['mean_sol']=cell['sum_sol']/cell['measured'] if cell['measured'] else None
    out['score_bands']={'since':since,'bands':bands,'status':'partial' if incomplete(zmeta) else 'ok',
                        'basis':'Entries deployed since `since`, banded by risk_sizing.adjusted_score (the score the ticket was sized on), '
                                'joined to dlmm_realized.jsonl. pending = open or not reconciled yet; sum/mean cover measured rows only.'}
    out['basis']=('Batches/routes: azimuth.service journal markers. Rejects: dlmm_pipeline_rejects.jsonl gates; conviction_floor is the larger of '
                  'its rows and the journal "Batch reject ... conviction score" lines. Deploys: distinct positions with a deploy row in '
                  'dlmm_transactions.jsonl; verified/unverified from dlmm_deploy_verifications.jsonl or report-guard receipts, unknown = no verdict on record.')
    return out

SEEN_STORE_ALERT_S=30*60   # store_errors>0 on every evidence cycle this long
SEEN_STORE_FRESH_S=15*60   # the newest evidence cycle must be this recent
CYCLE_STORE_RE=re.compile(r'cycle done — .*passed_screen=(\d+).*\bstore_errors=(\d+)')

def seen_store_errors(run, now):
    """The daemon's seen-store (Redis) failure streak from its `cycle done` lines, or None.

    Every screened pool is marked in the seen store; with Redis down each mark fails and the cycle line
    reads passed_screen>0 sent=0 with nothing else to show for it. Only cycles that screened a pool are
    evidence (a cycle with nothing screened never touches the store). A streak is the run of evidence
    cycles, newest backwards, all with store_errors>0; the newest must be recent."""
    msgs,status=_journal(run,'azimuth.service',['--since','@%d'%int(now-3*3600),'--grep','cycle done','-n','5000'],cap=4*1024*1024,timeout=6)
    rows=[]
    for ts,text in msgs:
        m=CYCLE_STORE_RE.search(text or '')
        if m and number(ts) and int(m.group(1))>0: rows.append((ts,int(m.group(2))))
    if not rows or now-rows[-1][0]>SEEN_STORE_FRESH_S or rows[-1][1]==0: return None
    start=rows[-1][0]; cycles=0
    for ts,n in reversed(rows):
        if n==0: break
        start=ts; cycles+=1
    return {'since':start,'age_s':round(now-start),'cycles':cycles,'last_errors':rows[-1][1]}

def brief_health(profile, run, now, statvfs=os.statvfs, meminfo='/proc/meminfo'):
    h={'units':[],'failed_units':[],'disk_free_pct':None,'mem_available_mb':None,'monitor_tick_age_s':None}
    try:
        out=run(['systemctl','--user','show',*CORE_UNITS,'--property=Id,ActiveState,SubState,UnitFileState'],timeout=4)
        for block in out.stdout.strip().split('\n\n'):
            u=dict(l.split('=',1) for l in block.splitlines() if '=' in l)
            if u.get('Id'): h['units'].append({'unit':u['Id'],'active':u.get('ActiveState'),'sub':u.get('SubState'),'enabled':u.get('UnitFileState')})
    except OSError: h['units_status']='unavailable'
    try:
        out=run(['systemctl','--user','list-units','--state=failed','--no-legend','--plain','--no-pager'],timeout=4)
        h['failed_units']=[l.split()[0] for l in out.stdout.splitlines() if l.strip() and UNIT_NAME.match(l.split()[0])][:40]
    except OSError: h['failed_units_status']='unavailable'
    try:
        # Its own query: the rent timer is opt-in, and an absent unit must not hide the core ones.
        out=run(['systemctl','--user','show',RENT_UNIT,'--property=Id,LoadState,ActiveState,Result,UnitFileState'],timeout=4)
        u=dict(l.split('=',1) for l in out.stdout.splitlines() if '=' in l)
        if u.get('Id')==RENT_UNIT: h['rent_unit']={'load':u.get('LoadState'),'active':u.get('ActiveState'),'result':u.get('Result')}
    except OSError: pass
    try:
        v=statvfs(str(profile)); h['disk_free_pct']=round(100*v.f_bavail/v.f_blocks,1) if v.f_blocks else None
    except OSError: pass
    try:
        with open(meminfo) as f:
            for line in f:
                if line.startswith('MemAvailable:'): h['mem_available_mb']=int(line.split()[1])//1024
    except (OSError,ValueError,IndexError): pass
    ticks,_=_journal(run,'azimuth-sol-monitor.service',['-n','1','--grep','^OBSERVER_TICK'])
    if not ticks: ticks,_=_journal(run,'azimuth-sol-monitor.service',['-n','1'])
    if ticks and number(ticks[-1][0]): h['monitor_tick_age_s']=round(now-ticks[-1][0])
    h['seen_store_errors']=seen_store_errors(run,now)
    return h

def brief_markers(memory, now):
    """Executor markers older than MARKER_STALE_S. Pending markers are written once per submission, so mtime is
    their age. A settlement rewrites its file on every retry, so its age is its own queued_at, else the close
    that opened it when the close journal has one; a stuck settlement would otherwise look fresh forever."""
    closed={}
    if (memory/'dlmm_settlements').is_dir() and any((memory/'dlmm_settlements').glob('*.json')):
        rows,_=read_jsonl(memory/'dlmm_closes.jsonl')
        for r in rows:
            if identifier(r.get('position')) and number(r.get('ts')) and r['position'] not in closed: closed[r['position']]=r['ts']
    stale={}; total=0; blocking=[]; minimum=None; reservations=[]
    for name in MARKER_DIRS:
        d=memory/name
        if not d.is_dir(): continue
        for f in d.glob('*.json'):
            total+=1
            try: born=f.stat().st_mtime
            except OSError: continue
            if name=='dlmm_settlements':
                if f.stem in closed: born=min(born,closed[f.stem])
                q=read_json(f)
                if isinstance(q,dict) and number(q.get('queued_at')): born=min(born,q['queued_at'])
                if minimum is None: minimum=_minimum_entry_lamports(memory)
                if settlement_blocks_entry(q,now,minimum) and now-born>SETTLEMENT_BLOCK_ALERT_S:
                    q=q if isinstance(q,dict) else {}
                    blocking.append({'position':f.stem,'age_s':round(now-born),'state':q.get('state'),'reason':q.get('reason'),
                                     'remaining_value_lamports':q.get('remaining_value_lamports'),
                                     'value_verdict':q.get('value_verdict')})
            if name=='dlmm_pending_deploys' and now-born>PENDING_DEPLOY_BLOCK_ALERT_S:
                try: q=read_json(f)
                except (OSError,ValueError): q=None
                if reservation_unreadable(q): reservations.append({'file':f.name,'age_s':round(now-born)})
            age=now-born
            if age>MARKER_STALE_S:
                c=stale.setdefault(name,{'count':0,'oldest_s':0})
                c['count']+=1; c['oldest_s']=max(c['oldest_s'],round(age))
    blocking.sort(key=lambda b:-b['age_s']); reservations.sort(key=lambda b:-b['age_s'])
    return {'total':total,'stale':stale,'entries_blocked_by':blocking,'pending_deploy_blocking':reservations,
            'wallet_floor':wallet_floor_block(memory,now),'ai_route':ai_route_verdict(memory,now),'slots_phantom':slots_phantom_block(memory,now),
            'basis':'Marker files in memories/'+','.join(MARKER_DIRS)+'; age = file mtime (settlement: its queued_at or close ts when older). '
                    'entries_blocked_by: settlement markers the executor entry gate refuses deploys for, older than %dm. '
                    'pending_deploy_blocking: unreadable deploy reservations (no valid lastValidBlockHeight) older than %dm. '
                    'wallet_floor: the running streak of pipeline wallet-floor refusals (dlmm_capacity_skips.jsonl) since the last deploy.'
                    %(SETTLEMENT_BLOCK_ALERT_S//60,PENDING_DEPLOY_BLOCK_ALERT_S//60)}

def _span(s):
    return '%.1fd'%(s/86400) if s>=86400 else '%.1fh'%(s/3600)

def brief_alerts(health, funnel, now, markers=None, mem_min=BRIEF_MEM_MIN_MB):
    """Each alert: code, message and id. id names one condition (per unit where several can fire), so a
    caller that remembers alerts can tell a new one from one still standing; messages carry live numbers."""
    a=[]
    def flag(code,msg,subject=None): a.append({'code':code,'message':msg,'id':code+(':'+subject if subject else '')})
    if health.get('disk_free_pct') is not None and health['disk_free_pct']<BRIEF_DISK_MIN_PCT: flag('disk_low','disk free %.1f%% < %d%%'%(health['disk_free_pct'],BRIEF_DISK_MIN_PCT))
    if health.get('mem_available_mb') is not None and health['mem_available_mb']<mem_min: flag('mem_low','MemAvailable %d MB < %d MB'%(health['mem_available_mb'],mem_min))
    seen={u['unit'] for u in health.get('units',[])}
    for u in health.get('units',[]):
        if u.get('active')!='active': flag('core_unit_down','%s is %s'%(u['unit'],u.get('active')),u['unit'])
        elif u.get('enabled') not in ('enabled','static','linked','alias'): flag('core_unit_not_enabled','%s active but %s: will not return after reboot'%(u['unit'],u.get('enabled')),u['unit'])
    for u in CORE_UNITS:
        if u not in seen and 'units_status' not in health: flag('core_unit_missing',u+' not reported by systemctl',u)
    if 'units_status' in health: flag('units_unknown','systemctl unit state unavailable')
    failed_core=[u for u in health.get('failed_units',[]) if u in CORE_UNITS]
    if failed_core: flag('failed_core_unit','failed: '+', '.join(failed_core))
    rent=health.get('rent_unit') or {}
    rent_bad=rent.get('load')=='loaded' and (rent.get('active')=='failed' or rent.get('result') not in (None,'','success'))
    if rent_bad: flag('rent_failing','%s %s (result %s): rent recovery is not running'%(RENT_UNIT,rent.get('active'),rent.get('result')))
    other=[u for u in health.get('failed_units',[]) if u not in CORE_UNITS and not (rent_bad and u==RENT_UNIT)]
    if other: flag('failed_units','%d failed user unit(s): %s'%(len(other),', '.join(other[:5])))
    last=funnel.get('last_deploy_ts')
    if last is None or now-last>BRIEF_DEPLOY_GAP_S:
        flag('no_deploy_12h','no deploy submitted in 12h'+('' if last is None else ' (last %.1fh ago)'%((now-last)/3600)))
    age=health.get('monitor_tick_age_s')
    if age is None: flag('monitor_tick_unknown','no monitor tick found in its journal')
    elif age>BRIEF_TICK_STALE_S: flag('monitor_tick_stale','monitor last tick %ds ago > %ds'%(age,BRIEF_TICK_STALE_S))
    se=health.get('seen_store_errors')
    if se and se.get('age_s',0)>=SEEN_STORE_ALERT_S:
        flag('seen_store_errors','daemon seen store (Redis) failing for %s: %d cycles screened pools and sent none (last cycle %d store errors)'%(
            _span(se['age_s']),se.get('cycles') or 0,se.get('last_errors') or 0))
    stale=(markers or {}).get('stale') or {}
    if stale:
        parts=['%s %d (oldest %s)'%(k,v['count'],_span(v['oldest_s'])) for k,v in sorted(stale.items())]
        flag('marker_stale','pending marker(s) older than %s: %s'%(_span(MARKER_STALE_S),', '.join(parts)))
    blocked=(markers or {}).get('entries_blocked_by') or []
    if blocked:
        b=blocked[0]
        flag('entries_blocked_by_settlement','ALL entries refused for %s by settlement %s… (%s%s)%s'%(
            _span(b['age_s']),b['position'][:8],b.get('state') or 'new',' '+b['reason'] if b.get('reason') else '',
            '' if len(blocked)==1 else ' +%d more'%(len(blocked)-1)))
    held=(markers or {}).get('pending_deploy_blocking') or []
    if held:
        flag('entries_blocked_by_pending_deploy','ALL entries refused for %s by unreadable deploy reservation %s (run dlmm_executor.js reconcile-stale-markers --execute)'%(
            _span(held[0]['age_s']),held[0]['file']))
    sp=(markers or {}).get('slots_phantom')
    if sp and sp.get('age_s',0)>=SLOTS_PHANTOM_ALERT_S:
        flag('slots_full_phantom','ALL %s entries refused for %s: Redis holds %d of %s slots but the portfolio API lists %d of them '
             '(phantom position; pipeline reconcile prunes after 24h of RPC unknown)'%(
            sp.get('mode') or '?',_span(sp['age_s']),sp['redis_count'],sp.get('cap'),sp['api_count']))
    ar=(markers or {}).get('ai_route')
    if ar and ar.get('wallet_refusal') is True:
        flag('entry_starved','ALL AI entries refused by the wallet (wallet_refusal): %s of %s agent turns in 6h ended in a '
             'wallet-level refusal; the AI route is not at fault and deterministic routing would meet the same refusal'%(
            ar.get('wallet_faults'),ar.get('turns')),'wallet_refusal')
    wf=(markers or {}).get('wallet_floor')
    if wf and wf.get('age_s',0)>=WALLET_FLOOR_ALERT_S:
        money=' (wallet %.3f SOL < %.3f SOL entry floor)'%(wf['balance_sol'],wf['floor_sol']) if wf.get('balance_sol') is not None and wf.get('floor_sol') is not None \
            else ' (wallet %.3f SOL)'%wf['balance_sol'] if wf.get('balance_sol') is not None else ''
        flag('entries_blocked_by_wallet_floor','ALL entries refused for %s by the wallet SOL floor: %d refusals, last %s%s'%(
            _span(wf['age_s']),wf.get('refusals') or 0,wf.get('reason') or 'wallet_floor',money))
    return a

def last_deploy_ts(memory):
    txs,_=tail(memory/'dlmm_transactions.jsonl',limit=100000,budget=4*1024*1024)
    ts=[r['ts'] for r in txs if r.get('kind')=='deploy' and number(r.get('ts'))]
    return max(ts) if ts else None

def alerts(profile, now=None, run=None, statvfs=os.statvfs, meminfo='/proc/meminfo'):
    """The unattended `alerts` command: only the panels its rules read, so a 10-minute timer stays cheap."""
    now=now or time.time(); run=run or bounded_run; memory=profile/'memories'
    out={'collected_at':now}
    out['health']=panel(brief_health,profile,run,now,statvfs,meminfo)
    out['funnel']=panel(lambda m:{'last_deploy_ts':last_deploy_ts(m)},memory)
    out['markers']=panel(brief_markers,memory,now)
    out['loss']=panel(loss_evidence,profile,now)
    out['alerts']=brief_alerts(out['health'],out['funnel'],now,out['markers'],ALERT_MEM_MIN_MB)+loss_alerts(out['loss'])
    for k in ('health','funnel','markers','loss'):
        if out[k].get('collection_error'): out['alerts'].append({'code':'section_unavailable','message':k+': '+out[k]['collection_error'],'id':'section_unavailable:'+k})
    return out

def brief(profile, now=None, hours=12, n=10, tz='UTC', run=None, statvfs=os.statvfs, meminfo='/proc/meminfo', since=None):
    now=now or time.time(); run=run or bounded_run; memory=profile/'memories'
    hours=max(1,min(168,int(hours))); n=max(1,min(50,int(n)))
    out={'collected_at':now,'hours':hours,'n':n}
    out['wallet']=panel(brief_wallet,memory,now,tz)
    out['positions']=panel(brief_positions,run,now)
    out['closes']=panel(brief_closes,memory,now,hours,n)
    out['funnel']=panel(brief_funnel,memory,run,now,hours)
    out['entry_funnel']=panel(entry_funnel,profile,run,now,since,out['wallet'].get('native_sol'),out['wallet'].get('as_of'))
    out['health']=panel(brief_health,profile,run,now,statvfs,meminfo)
    out['growth']=panel(growth_today,memory,now,tz,run)
    out['experiments']=panel(experiments,profile,cutover(None,now),now,run)
    out['markers']=panel(brief_markers,memory,now)
    out['loss']=panel(loss_evidence,profile,now)
    out['alerts']=brief_alerts(out['health'],out['funnel'],now,out['markers'])+loss_alerts(out['loss'])
    out['today']=panel(brief_today,out['wallet'],memory,now,tz,run)
    out['realized_7d']=panel(brief_realized,memory,now)
    for k in ('wallet','positions','closes','funnel','entry_funnel','health','markers','loss','today','realized_7d','growth','experiments'):
        if out[k].get('collection_error'): out['alerts'].append({'code':'section_unavailable','message':k+': '+out[k]['collection_error'],'id':'section_unavailable:'+k})
    return out

# Entry files are named <position>.json; only a base58 address may become a path or a journal pattern.
BASE58=re.compile(r'[1-9A-HJ-NP-Za-km-z]{32,44}')
ENTRY_ROUTES={'from_batch':'deterministic','from_signal':'ai'}

def read_entry(memory, position):
    if not isinstance(position,str) or not BASE58.fullmatch(position): return None
    try: row=read_json(memory/'dlmm_entries'/(position+'.json'))
    except (OSError,ValueError): return None
    return row if isinstance(row,dict) else None

def entry_route(entry):
    """dlmm_pipeline stamps risk_sizing.source: from_batch is the daemon's deterministic --from-batch run,
    from_signal is a single-pool run (the Hermes agent's pick, or a manual one). Older entries carry neither."""
    rs=entry.get('risk_sizing') if isinstance(entry,dict) else None
    return ENTRY_ROUTES.get(rs.get('source'),'unknown') if isinstance(rs,dict) else 'unknown'

def brief_realized(memory, now, days=7):
    """Realized SOL (the arbiter) by mode and by entry route for closes in the last `days`."""
    cut=now-days*86400
    real,rmeta=read_jsonl(memory/'dlmm_realized.jsonl')
    closes,cmeta=read_jsonl(memory/'dlmm_closes.jsonl')
    mode={r['position']:r['mode'] for r in closes if identifier(r.get('position')) and identifier(r.get('mode'))}
    by_mode={}; by_route={}
    def add(d,k,v):
        cell=d.setdefault(k,{'n':0,'measured':0,'sum_sol':None,'mean_sol':None})
        cell['n']+=1
        if number(v): cell['measured']+=1; cell['sum_sol']=(cell['sum_sol'] or 0)+v
    for r in keyed(real,'position',rmeta).values():
        t=r.get('closed_at')
        if not number(t) or t<cut or t>now: continue
        p=r['position']; v=r.get('realized_sol'); e=read_entry(memory,p)
        add(by_mode,mode.get(p,'unknown'),v)
        add(by_route,entry_route(e) if e else 'no_entry_file',v)
    for d in (by_mode,by_route):
        for cell in d.values(): cell['mean_sol']=cell['sum_sol']/cell['measured'] if cell['measured'] else None
    return {'days':days,'status':'partial' if incomplete(rmeta) or incomplete(cmeta) else 'ok','by_mode':by_mode,'by_route':by_route,
            'basis':'dlmm_realized.jsonl rows by closed_at. Mode from dlmm_closes.jsonl; route from the entry file risk_sizing.source '
                    '(from_batch = deterministic, from_signal = ai). n counts closes; sum/mean cover measured rows only; null = unmeasured, never 0.'}

# Realized-loss alerts. Bigger tickets make one bad close cost several times what it used to, so these rules
# page on realized SOL only: dlmm_closes.jsonl joined through the skill's own apply_realized, never the
# journal's pnl_sol mark. A close with no realized row yet is unmeasured: it is counted and named as such,
# never summed as 0. Alert only; nothing here trades or stops anything.
DAY_S=86400
LOSS_THRESHOLDS=(('ALERT_SINGLE_LOSS_SOL',0.05),('ALERT_DAY_LOSS_SOL',0.08),('ALERT_WEEK_LOSS_SOL',0.15))
# dlmm_monitor's emergency close reason: "EMERGENCY Stop-Loss (-14.20% <= -11.0% floor) ...".
EMERGENCY_SL=re.compile(r'EMERGENCY Stop-Loss \((-?\d+(?:\.\d+)?)% <= (-?\d+(?:\.\d+)?)% floor\)')
# Realized past this multiple of the floor means the exit filled far below where it fired: a gap or a rug.
EMERGENCY_GAP_MULT=2.0

def loss_thresholds(env=None):
    """Positive finite SOL amounts from the environment; anything else keeps the default and is reported."""
    env=os.environ if env is None else env
    out={}; invalid=[]
    for name,default in LOSS_THRESHOLDS:
        raw=env.get(name)
        try: v=float(raw) if raw not in (None,'') else default
        except ValueError: v=None
        if v is None or not math.isfinite(v) or v<=0: invalid.append(name); v=default
        out[name]=v
    return out,invalid

def _skill_apply_realized(profile):
    """The skill's apply_realized, loaded from the profile's scripts dir without touching sys.modules."""
    path=Path(profile)/'skills'/'solana-dlmm'/'scripts'/'dlmm_realized.py'
    spec=importlib.util.spec_from_file_location('azimuth_alerts_dlmm_realized',path)
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module.apply_realized

def loss_evidence(profile, now, env=None, apply_realized=None):
    memory=Path(profile)/'memories'
    thresholds,invalid=loss_thresholds(env)
    rows_,meta=read_jsonl(memory/'dlmm_closes.jsonl')
    # Copies: read_jsonl rows are shared, and apply_realized rewrites its records in place.
    week=[dict(r) for r in rows_ if isinstance(r,dict) and number(r.get('ts')) and now-7*DAY_S<=r['ts']<=now
          and r.get('dry_run') is not True]
    if week:
        # Pass the caller's path: an imported dlmm_realized resolves its own default to the repo checkout.
        (apply_realized or _skill_apply_realized(profile))(week,path=str(memory/'dlmm_realized.jsonl'))
    closes=[]
    for r in week:
        ok=r.get('pnl_basis')=='realized' and number(r.get('pnl_sol'))
        m=EMERGENCY_SL.search(r.get('reason') or '') if isinstance(r.get('reason'),str) else None
        closes.append({'position':r.get('position'),'pair':r.get('pair'),'ts':r['ts'],
                       'reason':clean(str(r.get('reason') or ''))[:80],
                       'realized_sol':r['pnl_sol'] if ok else None,
                       'realized_pct':r['pnl_pct'] if ok and number(r.get('pnl_pct')) else None,
                       'emergency_floor_pct':float(m.group(2)) if m else None})
    def window(seconds):
        cell=[c for c in closes if c['ts']>=now-seconds]
        got=[c['realized_sol'] for c in cell if c['realized_sol'] is not None]
        return {'closes':len(cell),'measured':len(got),'unmeasured':len(cell)-len(got),'realized_sol':sum(got) if got else None}
    return {'status':'partial' if incomplete(meta) else 'ok','source':meta,'now':now,'thresholds':thresholds,
            'invalid_thresholds':invalid,'closes':closes,'day':window(DAY_S),'week':window(7*DAY_S),
            'basis':'dlmm_closes.jsonl rows by ts, joined to dlmm_realized.jsonl through apply_realized. realized_sol '
                    'covers measured rows only; unmeasured = no realized row yet, never 0.'}

def _label(c): return c.get('pair') or (c.get('position') or '?')[:8]

def loss_alerts(loss):
    """Ids: one per close for the per-close rules (so each bad close pages once), one per window."""
    a=[]
    if not isinstance(loss,dict) or loss.get('collection_error') or 'closes' not in loss: return a
    def flag(code,msg,subject=None): a.append({'code':code,'message':msg,'id':code+(':'+subject if subject else '')})
    th=loss['thresholds']; now=loss['now']
    if loss.get('invalid_thresholds'):
        flag('loss_threshold_invalid','not a positive SOL amount, using the default: '+', '.join(loss['invalid_thresholds']))
    single=th['ALERT_SINGLE_LOSS_SOL']
    for c in loss['closes']:
        if c['ts']<now-DAY_S or not identifier(c.get('position')): continue
        v=c['realized_sol']; pct=c['realized_pct']; floor=c['emergency_floor_pct']
        if v is not None and v<=-single:
            flag('loss_single','%s close realized %+.4f SOL <= -%g (%s)'%(_label(c),v,single,c['reason']),c['position'])
        if floor is not None and pct is not None and floor<0 and pct<=EMERGENCY_GAP_MULT*floor:
            flag('loss_emergency_gap','%s EMERGENCY stop-loss realized %+.2f%%, worse than %gx the %.1f%% floor: '
                 'gap or rug, the exit filled far below its trigger'%(_label(c),pct,EMERGENCY_GAP_MULT,floor),c['position'])
    for key,code,name,span in (('day','loss_day','ALERT_DAY_LOSS_SOL','24h'),('week','loss_week','ALERT_WEEK_LOSS_SOL','7d')):
        w=loss[key]; limit=th[name]
        if w['realized_sol'] is not None and w['realized_sol']<=-limit:
            extra=', %d unmeasured (not counted)'%w['unmeasured'] if w['unmeasured'] else ''
            flag(code,'%s realized %+.4f SOL <= -%g over %d measured close(s)%s'%(span,w['realized_sol'],limit,w['measured'],extra))
    return a

def brief_today(wallet, memory, now, tz, run):
    """Today's native SOL delta against yesterday's last snapshot, and the part of today that was rent reclaim."""
    days=wallet.get('days') or []
    today=days[-1] if days else {}; prev=days[-2] if len(days)>1 else {}
    native=today.get('native_sol'); base=prev.get('native_sol')
    z=zone(tz); start=day_start(local_day(now,z),z)
    rent=dust_ledger(memory,start,run)
    delta=native-base if number(native) and number(base) else None
    reclaimed=rent['rent_recovered_lamports']/1e9 if lamports(rent.get('rent_recovered_lamports')) else None
    gain=rent.get('liquid_native_gain_sol')
    return {'day':today.get('day'),'tz':tz,'native_sol':native,'native_as_of':wallet.get('as_of') if today.get('status')=='partial_day' else None,
            'prev_day_native_sol':base,'rent_source':(rent.get('source_metadata') or {}).get('journal'),
            'native_delta_sol':delta,'rent_reclaimed_sol':reclaimed,'rent_native_gain_sol':gain,
            'native_delta_ex_rent_sol':delta-gain if delta is not None and number(gain) else None,
            'rent_tx':rent.get('executed_tx'),'rent_status':rent.get('status'),'d_external_sol':today.get('d_external_sol'),
            # Labeled partial: the total above goes null when any receipt is not yet verified (e.g. not ingested).
            'rent_verified_subtotal_sol':(rent.get('verified_subtotal') or {}).get('rent_recovered_lamports',0)/1e9 if rent.get('verified_subtotal') else None,
            'rent_verified_tx':(rent.get('verified_subtotal') or {}).get('transactions'),
            'basis':'native_delta = today\'s latest dlmm_nav native_sol minus yesterday\'s last ('+tz+' days). Rent: azimuth-sol-rent '
                    'receipts since local midnight verified against wallet transaction facts (null = unverified). rent_native_gain is the '
                    'rent wallet delta net of fees; a rent run after the latest NAV snapshot is counted here but not yet in native_sol.'}

# Trace: one position's lifecycle (or every position and reject of a pool/symbol) for an orchestrating agent.
TRACE_BATCH_LOOKBACK=2*3600
TRACE_COOLDOWN_SET=r'Re-entry cooldown set for|Pool cooldown set|Turnover pool cooled|REPEAT LOSS'
TRACE_HOLD_CAP=3*86400

def _ev(events, t, stage, source, **detail):
    events.append({'time':t if number(t) else None,'stage':stage,'source':source,**detail})

def hermes_decision(profile, delivery_id):
    """Last non-empty assistant message of the webhook session for one delivery (read-only, first 300 chars)."""
    identity=json.dumps([profile.name,'dlmm-signal',delivery_id],ensure_ascii=False,separators=(',',':')).encode()
    names=['webhook:dlmm-signal:'+delivery_id,'webhook:v2:'+base64.urlsafe_b64encode(identity).decode().rstrip('=')]
    try:
        with sqlite3.connect('file:'+str(profile/'state.db')+'?mode=ro',uri=True,timeout=1) as db:
            s=db.execute("SELECT id, started_at, ended_at, end_reason FROM sessions WHERE source='webhook' AND chat_id IN (?,?) ORDER BY started_at DESC LIMIT 2",names).fetchall()
            if not s: return {'status':'no_session'}
            m=db.execute("SELECT content, timestamp FROM messages WHERE session_id=? AND role='assistant' AND content IS NOT NULL AND content!='' ORDER BY id DESC LIMIT 1",(s[0][0],)).fetchone()
    except sqlite3.Error: return {'status':'unavailable'}
    out={'status':'ambiguous' if len(s)>1 else 'ok','session_id':s[0][0],'session_started_at':s[0][1],'session_ended_at':s[0][2],'end_reason':s[0][3]}
    if m: out.update(time=m[1],text=redact_text(re.sub(r'\s+',' ',str(m[0])).strip())[:300])
    else: out['status']='no_assistant_message'
    return out

def _monitor_marks(run, position, t0, t1):
    msgs,status=_journal(run,'azimuth-sol-monitor.service',['--since','@%d'%int(t0-60),'--until','@%d'%int(t1+60),
                         '--grep','^MONITOR_REPORT:.*'+position,'-n','20000'],cap=16*1024*1024,timeout=10)
    ticks=[]
    for t,m in msgs:
        try: rows=json.loads(m[len('MONITOR_REPORT:'):]).get('positions') or []
        except (ValueError,AttributeError): continue
        p=next((r for r in rows if isinstance(r,dict) and r.get('position')==position),None)
        if p: ticks.append((t,p))
    out={'status':status,'ticks':len(ticks),'basis':'Exit-monitor MONITOR_REPORT lines naming this position. pnl is a Meteora portfolio MARK.'}
    if ticks:
        pct=[(p['pnl_pct'],t) for t,p in ticks if number(p.get('pnl_pct'))]
        sol=[p['pnl_sol'] for _,p in ticks if number(p.get('pnl_sol'))]
        lo=min(pct,key=lambda x:x[0]) if pct else (None,None); hi=max(pct,key=lambda x:x[0]) if pct else (None,None)
        out.update(first=ticks[0][0],last=ticks[-1][0],oor_ticks=sum(1 for _,p in ticks if p.get('in_range') is False),
                   pnl_pct_min=lo[0],pnl_pct_min_at=lo[1],pnl_pct_max=hi[0],pnl_pct_max_at=hi[1],
                   pnl_sol_min=min(sol) if sol else None,pnl_sol_max=max(sol) if sol else None,
                   last_triggered_rules=ticks[-1][1].get('triggered_rules'))
    return out

def _symbol(row):
    s=row.get('base_symbol') or str(row.get('pair') or row.get('name') or '').split('-')[0]
    return s if isinstance(s,str) and s else None

def _basis(real):
    return 'realized' if real and number(real.get('realized_sol')) else 'unmeasured' if real else 'not_reconciled'

def trace_position(profile, state, position, now, run, closes, realized, rejects):
    memory=profile/'memories'; events=[]; sources={}
    entry=read_entry(memory,position) or {}
    rows=[r for r in closes if r.get('position')==position]
    exits=[r for r in rows if r.get('event') in (None,'exit') and number(r.get('ts'))]
    last=exits[-1] if exits else (rows[-1] if rows else {})
    real=realized.get(position)
    pool=entry.get('pool') or last.get('pool') or (real or {}).get('pool')
    sym=_symbol(entry) or _symbol(last) or (_symbol(real) if real else None)
    mode=entry.get('mode') or last.get('mode')
    t0=next((x for x in (entry.get('deployed_at'),(real or {}).get('created_at')) if number(x)),None)
    if t0 is None and exits and number(exits[-1].get('age_min')): t0=exits[-1]['ts']-exits[-1]['age_min']*60
    t1=exits[-1]['ts'] if exits else None
    summary={'position':position,'pool':pool,'symbol':sym,'pair':entry.get('pair') or last.get('pair'),'mode':mode,
             'route':entry_route(entry) if entry else 'no_entry_file','deployed_at':t0,'closed_at':t1,'state':'closed' if t1 else 'open_or_unknown',
             'close_reason':redact_text(str(last.get('reason')))[:160] if last.get('reason') else None,
             'realized_sol':real.get('realized_sol') if real and number(real.get('realized_sol')) else None,'pnl_basis':_basis(real)}
    if not (entry or rows or real): return {'status':'not_found','summary':summary,'events':[],'trace_sources':sources}
    # Batch + route + Hermes decision: the newest delivery before the deploy whose payload carries this pool.
    if t0 and pool:
        lo,hi=t0-TRACE_BATCH_LOOKBACK,t0+60
        dels,dmeta=tail(state/'solana_deliveries.jsonl',limit=200000,budget=16*1024*1024); sources['deliveries']=dmeta.get('status')
        pick=None; accepted={}
        for r in dels:
            t=r.get('observed_at')
            if not number(t) or t<lo or t>hi: continue
            if r.get('stage')=='accepted': accepted[r.get('delivery_id')]=r
            sig=r.get('signal')
            if r.get('stage')=='prepared' and isinstance(sig,dict) and any(isinstance(c,dict) and c.get('pool')==pool for c in sig.get('payload') or []):
                pick=r
        if pick:
            cands=[c for c in pick['signal'].get('payload') or [] if isinstance(c,dict)]
            _ev(events,pick['observed_at'],'batch_sent','solana_deliveries.jsonl',delivery_id=pick.get('delivery_id'),candidates=len(cands),
                pools=[{'symbol':_symbol(c),'score':c.get('score'),'mode':c.get('mode'),'this':c.get('pool')==pool} for c in cands][:10])
            a=accepted.get(pick.get('delivery_id'))
            if a: _ev(events,a['observed_at'],'webhook_accepted','solana_deliveries.jsonl',http_status=a.get('http_status'))
            if identifier(pick.get('delivery_id')):
                d=hermes_decision(profile,pick['delivery_id'])
                _ev(events,d.pop('time',None) or (a or pick)['observed_at'],'hermes_decision','state.db (read-only)',**d)
        msgs,status=_journal(run,'azimuth.service',['--since','@%d'%int(lo),'--until','@%d'%int(hi+60),
                             '--grep','SIGNAL batch sent|entry_route=|direct deploy done','-n','5000'],cap=4*1024*1024,timeout=8)
        sources['scanner_journal']=status
        # AI path: "SIGNAL batch sent ... SYM(score)" then its entry_route line. Deterministic path: the route
        # line ("batch not sent to Hermes") then "direct deploy done ... for SYM(score)". Anchor on whichever names the symbol.
        if sym:
            named=r'(?:.*[\s,])?'+re.escape(sym)+r'\('
            batch=direct=None
            for t,m in msgs:
                if not t: continue
                if t<=hi and (b:=re.search(r'scanner\[([a-z]+)\]: SIGNAL batch sent (\d+) pools: '+named,m)): batch=(t,b[1],m)
                if direct is None and (d:=re.search(r'scanner\[([a-z]+)\]: direct deploy done \(deployed=(true|false)\) for '+named,m)): direct=(t,d[1],d[2]=='true')
            route=None
            if batch:
                _ev(events,batch[0],'batch_logged','azimuth.service',line=redact_text(batch[2][batch[2].find('SIGNAL'):])[:200])
                route=next(((t,r) for t,m in msgs if t and batch[0]<=t<=batch[0]+30
                            and (r:=re.search(r'scanner\['+batch[1]+r'\]: entry_route=([a-z_]+)(?: reason=([a-z_]+))?',m))),None)
            elif direct:
                route=([(t,r) for t,m in msgs if t and direct[0]-900<=t<=direct[0]
                        and (r:=re.search(r'scanner\['+direct[1]+r'\]: entry_route=([a-z_]+)(?: reason=([a-z_]+))?',m))] or [None])[-1]
            if route: _ev(events,route[0],'route','azimuth.service',route=route[1][1],fallback_reason=route[1][2])
            if direct: _ev(events,direct[0],'direct_deploy','azimuth.service',deployed=direct[2])
        for r in rejects:
            if r.get('pool')==pool and number(r.get('ts')) and lo<=r['ts']<=hi:
                _ev(events,r['ts'],'pipeline_reject','dlmm_pipeline_rejects.jsonl',gate=r.get('gate'),mode=r.get('mode'))
    if entry:
        rs=entry.get('risk_sizing') if isinstance(entry.get('risk_sizing'),dict) else {}
        _ev(events,t0,'entry','dlmm_entries/'+position+'.json',entry_id=entry.get('entry_id'),mode=mode,strategy=entry.get('strategy'),
            size_sol=entry.get('size_sol'),route=summary['route'],entry_bin=entry.get('entry_bin'),bins_below=entry.get('bins_below'),
            bins_above=entry.get('bins_above'),score=rs.get('adjusted_score'),ticket_sol=rs.get('accepted_ticket_sol'),
            root_chain_id=entry.get('root_chain_id'),note='Entry metadata alone does not prove a landed transaction.')
        if isinstance(entry.get('active_bin_reanchor'),dict):
            _ev(events,t0,'active_bin_reanchor','dlmm_entries/'+position+'.json',
                **{k:v for k,v in entry['active_bin_reanchor'].items() if not isinstance(v,(dict,list)) and k not in ('time','stage','source')})
    if t0:
        m=_monitor_marks(run,position,t0,min(t1 or now,t0+TRACE_HOLD_CAP))
        _ev(events,m.get('first') or t0,'monitor_ticks','azimuth-sol-monitor.service',**m)
    for r in rows:
        _ev(events,r.get('ts'),'close' if r.get('event') in (None,'exit') else str(r.get('event')),'dlmm_closes.jsonl',
            reason=redact_text(str(r.get('reason') or ''))[:160],mark_pnl_pct=r.get('pnl_pct'),mark_pnl_sol=r.get('pnl_sol'),
            mark_basis=r.get('pnl_basis') or 'mark_unlabeled',age_min=r.get('age_min'),ai_holds=r.get('ai_holds'),
            peak_pnl=r.get('peak_pnl'),txs=len(r.get('txs') or []),dry_run=r.get('dry_run'))
    try:
        s=read_json(memory/'dlmm_settlements'/(position+'.json'))
        if isinstance(s,dict): _ev(events,s.get('last_attempt'),'settlement','dlmm_settlements/'+position+'.json',**select(s,'state reason emergency_exit remaining_raw'))
    except (OSError,ValueError): pass
    if real:
        _ev(events,real.get('fetched_at') or real.get('closed_at'),'realized','dlmm_realized.jsonl',pnl_basis=summary['pnl_basis'],
            **select(real,'realized_sol realized_pct deposit_sol withdrawal_sol fee_sol closed_at'))
    if t1:
        msgs,status=_journal(run,'azimuth-sol-monitor.service',['--since','@%d'%int(t1-120),'--until','@%d'%int(t1+300),
                             '--grep',TRACE_COOLDOWN_SET,'-n','500'])
        sources['cooldown_set_journal']=status
        for t,m in msgs:
            if (sym and re.search(r'(?:for|escalating) '+re.escape(sym.upper())+r'(?=[\s:]|$)',m)) or (pool and pool in m):
                _ev(events,t,'cooldown_set','azimuth-sol-monitor.service',line=redact_text(m)[:200])
        if pool:
            msgs,status=_journal(run,'azimuth.service',['--since','@%d'%int(t1),'--until','@%d'%int(min(now,t1+TRACE_HOLD_CAP)),
                                 '--grep','re-entry cooldown','-n','20000'],cap=4*1024*1024,timeout=8)
            sources['cooldown_hit_journal']=status
            hits=[(t,m) for t,m in msgs if '('+pool[:8] in m]
            if hits:
                _ev(events,hits[0][0],'cooldown_blocked','azimuth.service',count=len(hits),last=hits[-1][0],
                    first_line=redact_text(hits[0][1])[:160],last_line=redact_text(hits[-1][1])[:160])
    events.sort(key=lambda e:(e['time'] is None,e['time'] or 0))
    return {'status':'ok','summary':summary,'events':events,'trace_sources':sources}

def trace(profile, state, query, days=7, now=None, run=None):
    """`trace <position|pool|symbol>`: a position gets its full timeline; a pool or symbol lists its positions and rejects."""
    now=now or time.time(); run=run or bounded_run; memory=profile/'memories'
    days=max(1,min(30,int(days))); cut=now-days*86400; q=str(query).strip()
    closes,cmeta=read_jsonl(memory/'dlmm_closes.jsonl')
    real,rmeta=read_jsonl(memory/'dlmm_realized.jsonl'); realized=keyed(real,'position',rmeta)
    rejects,jmeta=tail(memory/'dlmm_pipeline_rejects.jsonl',limit=100000,budget=8*1024*1024)
    out={'collected_at':now,'query':q,'days':days,
         'sources':{'closes':cmeta.get('status'),'realized':rmeta.get('status'),'pipeline_rejects':jmeta.get('status')}}
    is_addr=bool(BASE58.fullmatch(q))
    if is_addr and (read_entry(memory,q) is not None or q in realized or any(r.get('position')==q for r in closes)):
        t=trace_position(profile,state,q,now,run,closes,realized,rejects)
        out['sources'].update(t.pop('trace_sources'))
        out.update(kind='position',**t)
        return out
    out['kind']='pool' if is_addr else 'symbol'
    sym=q.upper()
    # A pair name (NIO-SOL / SOL-NIO, any case) names the same token as its symbol.
    parts=sym.split('-')
    if not is_addr and len(parts)==2 and 'SOL' in parts and all(parts) and parts!=['SOL','SOL']:
        sym=parts[0] if parts[1]=='SOL' else parts[1]
    def match(row):
        if is_addr: return row.get('pool')==q
        s=_symbol(row); return bool(s) and s.upper()==sym
    found=set()
    for r in closes:
        if number(r.get('ts')) and r['ts']>=cut and identifier(r.get('position')) and match(r): found.add(r['position'])
    for r in realized.values():
        if number(r.get('closed_at')) and r['closed_at']>=cut and match(r): found.add(r['position'])
    entries={}
    try:
        with os.scandir(memory/'dlmm_entries') as it:
            recent=[e.name[:-5] for e in it if e.name.endswith('.json') and e.stat().st_mtime>=cut]
    except OSError: recent=[]
    for p in recent:
        row=read_entry(memory,p)
        if row and match(row): found.add(p); entries[p]=row
    positions=[]
    for p in found:
        entry=entries.get(p) or read_entry(memory,p) or {}
        rows=[r for r in closes if r.get('position')==p and r.get('event') in (None,'exit') and number(r.get('ts'))]
        z=realized.get(p); last=rows[-1] if rows else {}
        positions.append({'position':p,'pool':entry.get('pool') or last.get('pool') or (z or {}).get('pool'),'pair':entry.get('pair') or last.get('pair'),
                          'mode':entry.get('mode') or last.get('mode'),'route':entry_route(entry) if entry else 'no_entry_file',
                          'deployed_at':entry.get('deployed_at') or (z or {}).get('created_at'),'closed_at':last.get('ts'),
                          'close_reason':redact_text(str(last.get('reason')))[:120] if last.get('reason') else None,'hold_min':last.get('age_min'),
                          'realized_sol':z.get('realized_sol') if z and number(z.get('realized_sol')) else None,'pnl_basis':_basis(z)})
    positions.sort(key=lambda r:r['deployed_at'] if number(r['deployed_at']) else r['closed_at'] if number(r['closed_at']) else 0)
    rej=[{'ts':r['ts'],'gate':r.get('gate'),'mode':r.get('mode'),'pool':r.get('pool'),'name':r.get('name')}
         for r in rejects if number(r.get('ts')) and r['ts']>=cut and match(r)]
    gates={}
    for r in rej: gates[str(r['gate'])]=gates.get(str(r['gate']),0)+1
    measured=[p['realized_sol'] for p in positions if number(p['realized_sol'])]
    out.update(status='ok' if positions or rej else 'not_found',positions=positions,rejects=rej[-100:],rejects_total=len(rej),reject_gates=gates,
               realized_sum_sol=sum(measured) if measured else None,realized_measured=len(measured),
               basis='Positions from dlmm_closes, dlmm_realized and entry files touched in the window; trace one by position for its full timeline. '
                     'realized_sol is the arbiter; null = not measured.')
    return out

if __name__=='__main__':
    # argv: profile state since [zones,comma,separated] [daily | fast | slow | month YYYY-MM | rhmonth YYYY-MM | brief hours n | alerts | trace days query].
    # `daily` refreshes only the day-bucketed panels; `fast` and `slow` are the two halves of the
    # full snapshot (no argument) that the server refreshes on separate periods.
    zones=tuple(sys.argv[4].split(',')) if len(sys.argv)>4 and sys.argv[4] else ('UTC',)
    if len(sys.argv)>5 and sys.argv[5]=='brief':
        out=scrub(brief(Path(sys.argv[1]),hours=int(sys.argv[6]),n=int(sys.argv[7]),tz=zones[0],since=float(sys.argv[3] or 0)))
    elif len(sys.argv)>5 and sys.argv[5]=='alerts': out=scrub(alerts(Path(sys.argv[1])))
    elif len(sys.argv)>7 and sys.argv[5]=='trace':
        out=scrub(trace(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[7],days=int(sys.argv[6])))
    elif len(sys.argv)>5 and sys.argv[5]=='daily': out=clean(daily(Path(sys.argv[1]),sys.argv[3],zones))
    elif len(sys.argv)>6 and sys.argv[5]=='rhmonth':
        out=clean({'collected_at':time.time(),'robinhood':rh_month(Path(sys.argv[1])/'memories',time.time(),sys.argv[6],zones[0])})
    elif len(sys.argv)>6 and sys.argv[5]=='month':
        out=clean({'collected_at':time.time(),'north_star':north_star_month(Path(sys.argv[1])/'memories',time.time(),sys.argv[6],zones[0])})
    elif len(sys.argv)>5 and sys.argv[5]=='fast':
        now=time.time(); out=scrub({'collected_at':now,**fast_panels(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3],now)})
    elif len(sys.argv)>5 and sys.argv[5]=='slow': out=scrub(slow_panels(Path(sys.argv[1]),sys.argv[3],zones))
    else: out=collect(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3] if len(sys.argv)>3 else None,zones)
    print(json.dumps(out,allow_nan=False))
