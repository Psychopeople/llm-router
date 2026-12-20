"""Optional append-only transport for a *single* mini-SWE Stage session.

Use a new instance for each episode. Replaying earlier turns, modifying a
visible prefix, or losing the server must never silently advance hold state.
No model, feedback or environment credentials are required.
"""
from hashlib import sha256
import json
from pathlib import Path
import re
import threading

if __package__:
    from .native_stream import Pipe, MAX_FRAME
else:
    from native_stream import Pipe, MAX_FRAME


def require(ok, message):
    if not ok:
        raise ValueError("Stage session: "+message)


def encode(obj):
    return json.dumps(obj, separators=(",",":"), allow_nan=False).encode()


class StageHost:
    """Validate the executable once, outside the decision timing window."""

    def __init__(self, binary, expected, visible):
        self.binary = Path(binary).resolve(strict=True)
        self.visible = visible
        require(sha256(self.binary.read_bytes()).hexdigest()==expected, "executable changed")

    def episode(self, session):
        require(isinstance(session,str) and re.fullmatch(r"[0-9a-f]{32}",session), "session ID")
        return StageSession(session, self.visible, Pipe([str(self.binary)]))


class StageSession:
    def __init__(self, session, visible, pipe):
        self.session = session
        self.owner = threading.get_ident()
        self.visible = visible
        self.pipe = pipe
        self.history = []
        self.sent = 0
        self.drives = 0
        self.held = None
        self.last_bytes = 0

    def __enter__(self):
        return self

    def __exit__(self, typ, value, traceback):
        self.pipe.close(abort=typ is not None)

    def decide(self, messages):
        """Pass the official, cumulative visible history. Transmit only the new suffix."""
        require(not self.pipe.closed and threading.get_ident()==self.owner, "closed or wrong worker")
        try:
            projected = self.visible(messages)
            current = [encode(m) for m in projected]
            require(len(current)>len(self.history) and current[:len(self.history)]==self.history,
                    "duplicate, reversed or changed prefix")
            require(sum(map(len,current))+len(current)+1 < MAX_FRAME, "history limit")
            if projected[-1].get("extra",{}).get("interrupt_type")=="FormatError":
                require(self.held and all(m["role"]=="user" and
                        m.get("extra",{}).get("interrupt_type")=="FormatError"
                        for m in projected[len(self.history):]), "invalid format correction")
                self.history = current
                self.last_bytes = 0
                return dict(effort=self.held, reason="format_retry")
            head = encode(dict(session=self.session, sequence=self.drives))
            frame = head[:-1] + b',"append":[' + b','.join(current[self.sent:]) + b']}'
            reply = json.loads(self.pipe.ask(frame,30))
            require(reply["session"]==self.session and type(reply["drives"]) is int and
                    reply["drives"]==self.drives+1 and reply["messages"]==len(current),
                    "out-of-order reply")
            decision = reply["decision"]
            require(set(decision)=={"effort","reason","upstream","diagnostics"}
                    and decision["effort"] in ("low","medium","high")
                    and decision["reason"]==decision["upstream"]["source"], "unexpected routing result")
            self.history = current
            self.sent = len(current)
            self.drives += 1
            self.held = decision["effort"]
            self.last_bytes = len(frame)
            return decision
        except BaseException:
            self.pipe.close(abort=True)
            raise

    def libsy(self, messages, mode):
        """Drop-in for the Stage branch only, which skips format retries itself."""
        require(mode=="stage", "classification needs the original judge channel")
        return self.decide(messages)
