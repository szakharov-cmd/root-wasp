"""Cancel only this task's local inference connection; never kill unrelated processes."""
import contextlib
import http.client
import json
import socket
import threading

LOCK=threading.Lock()
CONNECTIONS={}
LOCAL=threading.local()

class TaskStopped(Exception):
    pass

@contextlib.contextmanager
def context(tid,check):
    old=getattr(LOCAL,"task",None)
    LOCAL.task=(tid,check)
    try: yield
    finally: LOCAL.task=old

def disconnect(tid):
    with LOCK:
        sock=CONNECTIONS.get(tid)
        if sock:
            try: sock.shutdown(socket.SHUT_RDWR)
            except OSError: pass

def chat(port,payload,timeout):
    tid,check=LOCAL.task
    check()
    conn=http.client.HTTPConnection("127.0.0.1",port,timeout=timeout)
    try:
        conn.connect()
        with LOCK: CONNECTIONS[tid]=conn.sock
        check()
        conn.request("POST","/api/chat",json.dumps(payload).encode(),{"Content-Type":"application/json"})
        response=conn.getresponse()
        data=response.read()
        check()
        if response.status>=400:
            try: error=json.loads(data).get("error","")
            except (ValueError,AttributeError): error=""
            raise ValueError(f"Ollama HTTP {response.status}: {str(error or response.reason)[:1000]}")
        return json.loads(data)
    except Exception:
        check()
        raise
    finally:
        with LOCK: CONNECTIONS.pop(tid,None)
        conn.close()
