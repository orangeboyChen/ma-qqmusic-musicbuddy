"""Bounded public reply progress for the native view's chunk-poll protocol."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from time import time
from typing import Any
from uuid import uuid4


@dataclass
class ChatRun:
    """One issued chat turn, never a repeating background prompt."""

    account_id: str
    queue_id: str
    turn: str = field(default_factory=lambda: uuid4().hex)
    started_ms: int = field(default_factory=lambda: int(time() * 1000))
    chunks: list[dict[str, Any]] = field(default_factory=list)
    sequence: int = 0
    result: dict[str, Any] | None = None
    error: str | None = None
    task: asyncio.Task[None] | None = None
    stages: set[str] = field(default_factory=set)
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def append(self, **chunk: Any) -> None:
        self.sequence += 1
        self.chunks.append({"chunkIdx": self.sequence, **chunk})
        del self.chunks[:-128]
        self.changed.set()

    def fail(self, message: str) -> None:
        self.error = message
        self.changed.set()

    async def wait(self, cursor: int) -> None:
        if self.sequence > cursor or self.result is not None or self.error:
            return
        self.changed.clear()
        try:
            async with asyncio.timeout(1):
                await self.changed.wait()
        except TimeoutError:
            pass

    def progress(self, stages: tuple[str, ...], timestamp: int, replace: bool = False) -> None:
        if replace:
            self.stages.clear()
            self.append(text="", msgType=1001, msgTimestampMs=timestamp, isLastChunk=0)
        for stage in stages:
            if stage not in self.stages and len(self.stages) < 128:
                self.stages.add(stage)
                self.append(
                    text="",
                    agentState={"agentStateText": stage[:8192]},
                    msgTimestampMs=timestamp,
                    isLastChunk=0,
                )

    def answer(self, result: dict[str, Any]) -> None:
        self.append(
            text=result["reply"],
            songs=result["songs"],
            progress=result.get("progress", ()),
            msgTimestampMs=result.get("answer_ms") or int(time() * 1000),
            isLastChunk=0,
        )

    def finish(self, result: dict[str, Any]) -> None:
        self.result = result
        self.append(text="", msgTimestampMs=int(time() * 1000), isLastChunk=1)

    def poll(self, cursor: int) -> dict[str, Any]:
        chunks = [
            {**chunk, "msgId": self.turn} for chunk in self.chunks if chunk["chunkIdx"] > cursor
        ]
        return {
            "chunks": chunks,
            **({"result": self.result} if self.result is not None else {}),
            **({"error": self.error} if self.error else {}),
        }
