"""Source-owned receiver lifecycle, discovery and normalized-store client ports.

Import is inert. Only the activated owner may publish a receiver or an explicit,
observable direct-FIFO route. Clients re-read discovery on every publication.
"""
import atexit
from datetime import datetime, timezone
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import socket
import stat
import struct
import threading
import time
import uuid

MAX_FRAME=8*1024*1024
RETRY_SECONDS=30.0
NOTICE_SECONDS=30.0
_OWNERS={}
_OWNER_LOCK=threading.RLock()
_LOCAL=threading.local()
_LOG=logging.getLogger(__name__)


class ReceiverUncertain(RuntimeError):
    """Retry the same request ID; never spill or silently use the legacy writer."""


class ReceiverRouteChanged(RuntimeError):
    """Discovery changed before direct admission; retry the identical request."""


def _now():return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def descriptor_path(project):
    from .paths import runtime_dir

    return runtime_dir(project) / "tracestorage" / "receiver.json"


def _discovery(project):
    path=descriptor_path(project)
    try:info=path.lstat()
    except FileNotFoundError:return None
    if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077:
        raise RuntimeError('Receiver discovery must be an owner-only regular file')
    value=json.loads(path.read_text())
    if value.get('version')!=1 or value.get('project')!=str(Path(project).resolve()):
        raise RuntimeError('Receiver discovery belongs to a different protocol/project')
    mode=value.get('mode','receiver' if value.get('state')=='ready' else 'stopped')
    if mode not in {'receiver','direct-fifo','stopped'}:raise RuntimeError('Invalid normalized writer route')
    value['mode']=mode
    if mode=='receiver':
        address=value.get('address','')
        if not re.fullmatch(r'127\.0\.0\.1:[0-9]{1,5}',address) or not 0<int(address.rsplit(':',1)[1])<65536:
            raise RuntimeError('Receiver address must be a numeric loopback endpoint')
        if not re.fullmatch('[0-9a-f]{64}',value.get('token','')):raise RuntimeError('Invalid receiver capability')
    elif mode=='direct-fifo' and value.get('admission')!='fifo':
        raise RuntimeError('Direct normalized writes require FIFO admission')
    return value


def descriptor(project):
    value=_discovery(project)
    if value is not None and (value['mode']=='stopped' or value.get('state')!='ready'):
        raise RuntimeError('Native receiver is stopped; legacy fallback refused')
    return value


def receiver_status(project):
    """Read-only Ops port; deliberately excludes address and capability token."""
    value=_discovery(project)
    if value is None:
        from .paths import runtime_dir

        migrated = (runtime_dir(project) / "tracestorage" / "events.sqlite").exists()
        return dict(mode='stopped' if migrated else 'inactive',since=None,
                    reason='No native writer discovery' if migrated else 'Storage has not been migrated')
    return {key:value.get(key) for key in ('mode','since','reason','pid','retry_attempts','last_retry','last_notice','notice_error')}


def enabled(project):
    # Even stopped/invalid discovery keeps native routing enabled. Never spill
    # into legacy databases because a normalized route has become unavailable.
    from .paths import runtime_dir

    return (
        descriptor_path(project).exists()
        or descriptor_path(project).is_symlink()
        or (runtime_dir(project) / "tracestorage" / "events.sqlite").exists()
    )


def _direct_allowed(project):
    value=descriptor(project)
    if value is None or value['mode']!='direct-fifo':raise ReceiverRouteChanged('Direct FIFO route changed before admission')


def _read(stream,size):
    chunks=[]
    while size:
        part=stream.recv(size)
        if not part:raise OSError('Receiver disconnected before ACK')
        chunks.append(part);size-=len(part)
    return b''.join(chunks)


def exchange(project, *, request=None, operations=None, request_id=None, command=None, timeout=5.0):
    packet={}
    if request is not None:packet['request']=request
    if operations is not None:packet.update(operations=operations,request_id=request_id)
    if command is not None:packet['command']=command
    # Normalize once, so receipt fingerprints agree across transport changes.
    raw=json.dumps(packet,ensure_ascii=False,separators=(',',':'),allow_nan=False,default=str).encode()
    if len(raw)>MAX_FRAME-100:raise ValueError('Receiver frame exceeds 8MiB')
    packet=json.loads(raw)
    cache=getattr(_LOCAL,'connections',None)
    if cache is None:cache=_LOCAL.connections={}
    direct=getattr(_LOCAL,'direct',None)
    if direct is None:direct=_LOCAL.direct={}
    root=str(Path(project).resolve())
    for attempt in range(3):
        endpoint=descriptor(project)
        if endpoint is None:raise RuntimeError('Native receiver discovery is missing; legacy fallback refused')
        route=endpoint['mode'];generation=endpoint.get('generation',endpoint.get('token'))
        key=(os.getpid(),root,generation)
        for entries in (cache,direct):
            for previous in list(entries):
                if previous[0]!=key[0] or previous[1]==root and (previous!=key or entries is cache and route!='receiver' or entries is direct and route!='direct-fifo'):
                    old=entries.pop(previous)
                    if entries is cache:old.close()
        stream=None
        try:
            if route=='direct-fifo':
                os.environ['TRACESTORAGE_WRITER_ADMISSION']='fifo'
                if key not in direct:
                    import spec_editor_core
                    if len(direct)>=16:direct.pop(next(iter(direct)))
                    direct[key]=spec_editor_core.FifoJournal(root)
                return direct[key].exchange(raw.decode())
            if key not in cache and len(cache)>=16:cache.pop(next(iter(cache))).close()
            stream=cache.get(key)
            if stream is None:
                host,port=endpoint['address'].rsplit(':',1)
                stream=socket.create_connection((host,int(port)),timeout=timeout)
                stream.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1);cache[key]=stream
            stream.settimeout(timeout)
            wire=json.dumps(dict(packet,token=endpoint['token']),ensure_ascii=False,separators=(',',':')).encode()
            stream.sendall(struct.pack('!I',len(wire))+wire)
            size=struct.unpack('!I',_read(stream,4))[0]
            if size>MAX_FRAME:raise OSError('Receiver ACK exceeds 8MiB')
            response=json.loads(_read(stream,size))
            if 'Err' in response:raise RuntimeError(response['Err'])
            return response['Ok']
        except ReceiverRouteChanged:
            if attempt==2:raise
        except (OSError,ValueError,KeyError) as error:
            if route=='direct-fifo':raise  # propagate native errors; never substitute another store
            if stream is not None:stream.close()
            cache.pop(key,None)
            if attempt==2:
                raise ReceiverUncertain(f'Receiver ACK unavailable; retry the same request ID {request_id or (request or {}).get("request_id", "(read)")}; legacy fallback refused') from error


def continuity(project):return exchange(project,command='continuity')['value']


def append_guarded(project,event, *, observation=None):
    """Caller invokes Source.guard_journal_owner before this port."""
    from src.journal import store
    from src.journal.models import JournalEvent
    request_id=getattr(event,'_native_request_id',None)
    if request_id is None:
        request_id=uuid.uuid4().hex;object.__setattr__(event,'_native_request_id',request_id)
    value=event.model_dump(mode='json')
    if observation:value['observation']=observation
    result=exchange(project,request={'owner':None,'request_id':request_id,'event':value})['value']
    store.append_stored.set(True)
    return JournalEvent.model_construct(**result)


def append_operations(project,records):
    if not records:return []
    from src.journal import store
    from src.journal.models import now_ts
    if any(not row.get('element_id') or not row.get('operation') for row in records):raise ValueError('op event needs a non-empty element_id and operation')
    rows=[{**{key:r.get(key) for key in store.OP_EVENT_FIELDS},**{key:r[key] for key in ('trace_id','actor_user','source') if key in r}} for r in records]
    for row in rows:
        row['ts']=row['ts'] or now_ts();row['host']=row['host'] or store.default_host(project)
    required=[name for name,declaration in store.OP_EVENT_COLUMNS if 'NOT NULL' in declaration]
    if any(row.get(name) is None for row in rows for name in required):raise ValueError('Operation row misses a field required by the Source schema')
    return exchange(project,operations=rows,request_id=uuid.uuid4().hex)['value']


class Owner:
    def __init__(self,project):
        from .activation import require_access,require_drained_legacy_spill
        require_access(project);require_drained_legacy_spill(project)
        self.project=Path(project).resolve();self.pid=os.getpid();self.closed=False
        self.native=None;self.value={};self._thread=None;self._stop=threading.Event()
        self._last_notice=None;self._next_retry=0
        # A lifetime kernel lease serializes startup, degradation and retries.
        # Old receivers without this lease are still protected by their PID.
        path=descriptor_path(self.project)
        self._lease=os.open(path.with_name('receiver.lock'),os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            fcntl.flock(self._lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
            previous=_discovery(self.project)
            if previous and previous.get('state')=='ready' and type(previous.get('pid')) is int:
                try:os.kill(previous['pid'],0)
                except ProcessLookupError:pass
                else:raise RuntimeError('A live native writer owner is already published')
            if previous and previous.get('mode')=='direct-fifo':
                # A coordinator restart must not hide a long degraded period.
                self.value=previous
                if previous.get('last_notice'):
                    try:
                        age=max(0.,(datetime.now(timezone.utc)-datetime.fromisoformat(previous['last_notice'].replace('Z','+00:00'))).total_seconds())
                        self._last_notice=time.monotonic()-age
                    except (TypeError,ValueError):pass
        except BaseException:
            os.close(self._lease);raise
        atexit.register(self.close)
    def _publish(self):
        path=descriptor_path(self.project);temporary=path.with_name('receiver.'+uuid.uuid4().hex+'.tmp')
        fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as output:
            json.dump(self.value,output);output.flush();os.fsync(output.fileno())
        os.replace(temporary,path)
        fd=os.open(path.parent,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)
    def _background(self):
        if self._thread is not None:return
        def tick():
            while not self._stop.wait(.1):
                try:self.pump_refusals()
                except Exception:_LOG.exception('Durable refusal outbox retained for retry')
                try:self.pump_history()
                except Exception:_LOG.exception('Native history publication failed; receiver retries remain active')
                if self.native is None and time.monotonic()>=self._next_retry:
                    try:ensure_receiver(self.project)
                    except Exception:_LOG.exception('Native writer retry could not publish a route')
        self._thread=threading.Thread(target=tick,name='native-writer-maintenance',daemon=True);self._thread.start()
    def start(self):
        if self.closed:raise RuntimeError('Native writer owner is closed')
        if self.native is not None:return self
        import spec_editor_core
        native=spec_editor_core.JournalReceiver(str(self.project))
        previous=self.value
        self.value=dict(native.endpoint(),version=1,project=str(self.project),pid=self.pid,state='ready',
                        mode='receiver',since=_now(),reason=None,generation=uuid.uuid4().hex,
                        retry_attempts=previous.get('retry_attempts',0),last_retry=previous.get('last_retry'))
        try:self._publish()
        except BaseException:
            self.value=previous;native.close();raise
        self.native=native
        try:self.pump_refusals()
        except Exception:_LOG.exception('Durable refusal outbox retained for retry')
        self._background()
        if previous.get('mode')=='direct-fifo':_LOG.warning('Native receiver recovered; direct FIFO degradation ended')
        return self
    def degrade(self,error):
        # Never publish a different store: Store::open_fifo requires migration_complete.
        from .activation import require_access
        require_access(self.project)
        os.environ['TRACESTORAGE_WRITER_ADMISSION']='fifo'
        reason=re.sub(r'\b[0-9a-f]{64}\b','[redacted]',str(error))[:1024] or type(error).__name__
        since=self.value.get('since') if self.value.get('mode')=='direct-fifo' else _now()
        self.value=dict(version=1,project=str(self.project),pid=self.pid,state='ready',mode='direct-fifo',
                        admission='fifo',since=since,reason=reason,generation=self.value.get('generation') if self.value.get('mode')=='direct-fifo' else uuid.uuid4().hex,
                        retry_attempts=self.value.get('retry_attempts',0)+1,last_retry=_now(),last_notice=self.value.get('last_notice'))
        self._next_retry=time.monotonic()+RETRY_SECONDS
        self._publish()
        # Verify the only writable target before returning a degraded success.
        continuity(self.project)
        try:self.pump_refusals()
        except Exception:_LOG.exception('Durable refusal outbox retained for retry')
        now=time.monotonic()
        if self._last_notice is None or now-self._last_notice>=NOTICE_SECONDS:
            self._last_notice=now
            _LOG.warning('Native receiver unavailable; using normalized direct FIFO: %s',reason)
            try:
                from src.journal.writer import JournalWriter
                JournalWriter(self.project).append('tracestorage/receiver-unavailable',
                    dict(reason=reason,mode='direct-fifo',since=since,retry_attempt=self.value['retry_attempts']))
                self.value['notice_error']=None
            except Exception as exc:
                self.value['notice_error']=type(exc).__name__
                _LOG.exception('Could not journal receiver degradation; Ops must inspect receiver_status')
            self.value['last_notice']=_now();self._publish()
        self._background()
        return self
    def close(self):
        if os.getpid()!=self.pid:return
        with _OWNER_LOCK:
            if self.closed:return
            self.closed=True;self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():self._thread.join()
        with _OWNER_LOCK:
            try:
                if self.value:
                    self.value.update(state='stopped',mode='stopped',since=_now());self._publish()
                if self.native is not None:self.native.close()
            finally:os.close(self._lease)
    def pump_history(self):
        from .history import advance
        advance(self.project)
    def pump_refusals(self):
        # Compatibility with earlier receiving trees; Task 23's Source patch
        # owns the outbox and gives wheel-less processes a durable enqueue port.
        try:from src.native_refusals import drain
        except ModuleNotFoundError as error:
            if error.name!='src.native_refusals':raise
            return 0
        return drain(self.project,lambda request:exchange(self.project,request=request))


def _owner(project):
    key=(os.getpid(),str(Path(project).resolve()))
    owner=_OWNERS.get(key)
    if owner is None or owner.closed:owner=_OWNERS[key]=Owner(project)
    return owner


def start_receiver(project):
    """Explicit retry/start; errors stay errors until the owner chooses degradation."""
    with _OWNER_LOCK:return _owner(project).start()


def ensure_receiver(project):
    """CONTROL startup and paced retries: keep serving through normalized FIFO."""
    with _OWNER_LOCK:
        owner=_owner(project)  # authorization/ownership failures never enable fallback
        try:return owner.start()
        except Exception as error:return owner.degrade(error)
