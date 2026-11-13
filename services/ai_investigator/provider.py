"""OpenAI Responses function calls and a deterministic adapter with the same boundary."""

import json
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol, cast

import openai
from openai.types.responses import ResponseInputParam, ToolParam
from pydantic import BaseModel

from services.ai_investigator.models import Report


@dataclass(frozen=True)
class Call:
    call_id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class Turn:
    calls: tuple[Call, ...] = ()
    report: str | None = None


class ModelError(RuntimeError):
    """Provider failure safe to show in CLI output and saved manifests."""


class ModelSession(Protocol):
    async def next(self, outputs: list[tuple[str, dict[str, object]]]) -> Turn: ...


class Provider(Protocol):
    @property
    def model(self) -> str: ...

    def session(
        self,
        instructions: str,
        question: str,
        schemas: list[dict[str, object]],
        *,
        output_schema: type[BaseModel] = Report,
    ) -> ModelSession: ...


class OpenAIProvider:
    def __init__(self, *, model: str | None = None) -> None:
        key = os.getenv("OPENAI_API_KEY")
        if not key or not key.strip():
            raise ModelError("OPENAI_API_KEY is required for real model mode")
        self.model = model or os.getenv("BLACKSTART_INVESTIGATOR_MODEL") or "gpt-4.1-mini"
        self._client = openai.AsyncOpenAI(api_key=key, timeout=20, max_retries=0)

    async def close(self) -> None:
        await self._client.close()

    def session(
        self,
        instructions: str,
        question: str,
        schemas: list[dict[str, object]],
        *,
        output_schema: type[BaseModel] = Report,
    ) -> ModelSession:
        return _OpenAISession(
            self._client, self.model, instructions, question, schemas, output_schema
        )


class _OpenAISession:
    def __init__(
        self,
        client: openai.AsyncOpenAI,
        model: str,
        instructions: str,
        question: str,
        schemas: list[dict[str, object]],
        output_schema: type[BaseModel],
    ) -> None:
        self.output_schema = output_schema
        self.client = client
        self.model = model
        self.instructions = instructions
        self.schemas = cast(list[ToolParam], schemas)
        self.items: ResponseInputParam = [{"role": "user", "content": question}]

    async def next(self, outputs: list[tuple[str, dict[str, object]]]) -> Turn:
        self.items.extend(
            {"type": "function_call_output", "call_id": identity, "output": json.dumps(result)}
            for identity, result in outputs
        )
        try:
            response = await self.client.responses.create(
                model=self.model,
                instructions=self.instructions,
                input=self.items,
                tools=self.schemas,
                parallel_tool_calls=False,
                store=False,
                max_output_tokens=3200,
                include=["reasoning.encrypted_content"],
                text={
                    "format": {
                        "type": "json_schema",
                        "name": (
                            "investigation_report"
                            if self.output_schema is Report
                            else "operation_recommendation"
                        ),
                        "schema": self.output_schema.model_json_schema(),
                        "strict": True,
                    }
                },
            )
        except openai.APITimeoutError:
            raise ModelError("model provider timed out") from None
        except openai.APIStatusError as exc:
            raise ModelError(f"model provider rejected request (HTTP {exc.status_code})") from None
        except openai.APIError:
            raise ModelError("model provider request failed") from None
        if response.status != "completed":
            raise ModelError("model provider returned an incomplete response")
        # Replay returned items (including reasoning metadata) for stateless tool continuation.
        self.items.extend(
            cast(
                ResponseInputParam,
                [item.model_dump(mode="json", exclude_none=True) for item in response.output],
            )
        )
        calls = tuple(
            Call(item.call_id, item.name, item.arguments)
            for item in response.output
            if item.type == "function_call"
        )
        return Turn(calls=calls) if calls else Turn(report=response.output_text)


type Script = Callable[[list[tuple[str, dict[str, object]]]], Awaitable[Turn]]


@dataclass(frozen=True)
class ScriptedProvider:
    """The script only sees the previous dispatch results, like the provider."""

    build: Callable[[], Script]
    model: str = "scripted-test"

    def session(
        self,
        instructions: str,
        question: str,
        schemas: list[dict[str, object]],
        *,
        output_schema: type[BaseModel] = Report,
    ) -> ModelSession:
        return _ScriptedSession(self.build())


@dataclass(frozen=True)
class _ScriptedSession:
    script: Script

    async def next(self, outputs: list[tuple[str, dict[str, object]]]) -> Turn:
        return await self.script(outputs)
