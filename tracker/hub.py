"""One live channel for the Desk: an in-memory hub that open pages follow over Server-Sent Events.

Producers publish whole payloads (the same JSON the polling endpoints answer) into a topic. Each event gets a
revision; a page that reconnects with its last revision gets only what it missed while that is still in the ring,
otherwise a fresh snapshot of every topic it follows. Revisions carry a boot id, so an id from before a restart is
never mistaken for a current one. Pure standard library; no network or file access here.
"""
from __future__ import annotations

import json
import secrets
import threading
from collections import deque
from typing import Callable, Dict, Iterable, List, Optional, Tuple

TOPICS = ("live", "held", "today", "lean", "ctx", "story")   # the Desk's feeds (flow and plays still poll)
RING = 500            # events kept for resume
QUEUE_MAX = 200       # events a slow page may fall behind before it is sent a fresh snapshot instead
MAX_SUBSCRIBERS = 4   # browsers allow ~6 connections per host; leave room for the page's own fetches
HEARTBEAT_S = 15
OPS = ("snapshot", "upsert")


def parse_topics(raw: str) -> Optional[Tuple[str, ...]]:
    """'live,held' -> ('live', 'held'); None if empty or any name is unknown."""
    names = tuple(dict.fromkeys(t.strip() for t in (raw or "").split(",") if t.strip()))
    if not names or len(names) > len(TOPICS) or any(t not in TOPICS for t in names):
        return None
    return names


def frame(event: Optional[dict] = None, comment: str = "") -> bytes:
    """One SSE frame: an event (id, name, JSON data) or a comment line."""
    if event is None:
        return (": %s\n\n" % comment).encode()
    body = json.dumps({"op": event["op"], "data": event["data"]}, separators=(",", ":"))
    return ("id: %s\nevent: %s\ndata: %s\n\n" % (event["id"], event["topic"], body)).encode()


class Subscriber:
    def __init__(self, topics: Tuple[str, ...]):
        self.topics = topics
        self.queue: deque = deque()
        self.resnap = False   # fell too far behind: send snapshots instead of the backlog
        self.cond = threading.Condition()

    def push(self, event: dict) -> None:
        with self.cond:
            if len(self.queue) >= QUEUE_MAX:
                self.queue.clear()
                self.resnap = True
            else:
                self.queue.append(event)
            self.cond.notify()

    def take(self, timeout: float) -> Tuple[List[dict], bool]:
        """Wait up to timeout for events; returns (events, needs_snapshot)."""
        with self.cond:
            if not self.queue and not self.resnap:
                self.cond.wait(timeout)
            out, snap = list(self.queue), self.resnap
            self.queue.clear()
            self.resnap = False
            return out, snap

    def wake(self) -> None:
        with self.cond:
            self.cond.notify()


class Hub:
    def __init__(self, boot: Optional[str] = None):
        self.boot = boot or secrets.token_hex(3)
        self.rev = 0
        self.last: Dict[str, dict] = {}
        self.ring: deque = deque(maxlen=RING)
        self.subs: List[Subscriber] = []
        self.lock = threading.Lock()

    # ---- producers
    def publish(self, topic: str, op: str, data: object, always: bool = False) -> Optional[dict]:
        """Record and fan out one event; returns it, or None when the payload is unchanged (nothing sent) unless
        always is set (feeds whose page shows "checked at", so a quiet market still reads as checked)."""
        if topic not in TOPICS or op not in OPS:
            raise ValueError("unknown topic or op")
        with self.lock:
            prev = self.last.get(topic)
            if prev is not None and prev["data"] == data and not always:
                return None
            self.rev += 1
            event = {"id": "%s-%d" % (self.boot, self.rev), "rev": self.rev, "topic": topic, "op": op, "data": data}
            self.last[topic] = event
            self.ring.append(event)
            subs = [s for s in self.subs if topic in s.topics]
        for s in subs:   # outside the lock: a slow page never holds up the producer
            s.push(event)
        return event

    # ---- pages
    def subscribe(self, topics: Tuple[str, ...]) -> Optional[Subscriber]:
        with self.lock:
            if len(self.subs) >= MAX_SUBSCRIBERS:
                return None
            s = Subscriber(topics)
            self.subs.append(s)
            return s

    def unsubscribe(self, sub: Subscriber) -> None:
        with self.lock:
            if sub in self.subs:
                self.subs.remove(sub)

    def count(self) -> int:
        with self.lock:
            return len(self.subs)

    def snapshot(self, topics: Iterable[str]) -> List[dict]:
        with self.lock:
            return [{**self.last[t], "op": "snapshot"} for t in topics if t in self.last]

    def resume(self, last_id: str, topics: Tuple[str, ...]) -> List[dict]:
        """What a page that saw last_id missed; snapshots when the id is from another boot or older than the ring."""
        boot, _, num = (last_id or "").partition("-")
        with self.lock:
            oldest = self.ring[0]["rev"] if self.ring else self.rev + 1
            if boot == self.boot and num.isdigit() and oldest - 1 <= int(num) <= self.rev:
                return [e for e in self.ring if e["rev"] > int(num) and e["topic"] in topics]
        return self.snapshot(topics)


ALWAYS_EVERY_S = 30   # feeds this slow are sent each time they run, changed or not


class Ticker:
    """Calls each topic's producer at its own interval, only while a page is following; publishes changes."""

    def __init__(self, hub: Hub, producers: Dict[str, Tuple[float, Callable[[], object]]],
                 clock: Callable[[], float], log=None):
        self.hub, self.producers, self.clock, self.log = hub, producers, clock, log
        self.due: Dict[str, float] = {}
        self.stop = threading.Event()

    def step(self) -> List[str]:
        """One pass: run every producer that is due. Returns the topics run (empty with no subscribers)."""
        if not self.hub.count():
            self.due.clear()   # first page to arrive gets fresh data at once
            return []
        now, ran = self.clock(), []
        for topic, (every, fn) in self.producers.items():
            if now < self.due.get(topic, 0):
                continue
            self.due[topic] = now + every
            ran.append(topic)
            try:
                self.hub.publish(topic, "upsert", fn(), always=every >= ALWAYS_EVERY_S)
            except Exception:   # one bad feed must not stop the others; the page keeps its last data
                if self.log:
                    self.log.exception("hub producer %s failed", topic)
        return ran

    def run(self, tick_s: float = 1.0) -> None:
        while not self.stop.wait(tick_s):
            self.step()


def start_tickers(hub: Hub, producers: Dict[str, Tuple[float, Callable[[], object]]], clock: Callable[[], float],
                  stop: threading.Event, log=None, tick_s: float = 1.0) -> List[threading.Thread]:
    """One thread per feed, so a slow one (a subprocess, a Yahoo call) never holds up live prices."""
    threads = []
    for topic, prod in producers.items():
        t = Ticker(hub, {topic: prod}, clock, log)
        t.stop = stop
        th = threading.Thread(target=t.run, args=(tick_s,), daemon=True, name="hub-" + topic)
        th.start()
        threads.append(th)
    return threads
