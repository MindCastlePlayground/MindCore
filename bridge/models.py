from dataclasses import dataclass


@dataclass(frozen=True)
class AgentMessage:
    id: str
    text: str


class BridgeError(RuntimeError):
    """A user-readable error that never includes credential contents."""


class Stopped(BridgeError):
    """The local waiter was cancelled."""
