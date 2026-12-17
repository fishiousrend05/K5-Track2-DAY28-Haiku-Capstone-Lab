"""Dựng agent cho một lượt và đọc kết quả lượt đó (tool_calls, denied_tools, câu trả lời, interrupt)."""
from __future__ import annotations

from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_openai import ChatOpenAI

from ..common.settings import env
from .prompt import NUDGE, SYSTEM_PROMPT
from .tools import DENY_PREFIX

RECURSION_LIMIT = 16


def make_llm(sub: str, thread_key: str, headers: dict | None = None) -> ChatOpenAI:
    return ChatOpenAI(
        default_headers=headers or None,   # traceparent (CP6): LiteLLM langfuse_otel nhận làm span cha
        model="llm", base_url=env("LITELLM_URL", "http://litellm:4000") + "/v1", api_key=env("LITELLM_KEY"),
        temperature=0, max_tokens=4096, timeout=60,
        max_retries=8,   # 429/5xx (Gemini free tier 15 RPM): SDK lùi 0.5..8 s (~40 s tổng), tôn trọng Retry-After
        # metadata để LiteLLM/Langfuse gom trace theo phiên (CP6), không chứa bí mật
        extra_body={"metadata": {"session_id": thread_key, "trace_user_id": sub, "tags": ["agent-api"],
                                 "trace_name": "agent-chat"}})


def make_agent(tools: list, sub: str, thread_key: str, checkpointer, headers: dict | None = None):
    return create_agent(make_llm(sub, thread_key, headers), tools, system_prompt=SYSTEM_PROMPT, checkpointer=checkpointer)


def config(thread_key: str, callbacks: list | None = None) -> dict:
    cfg = {"configurable": {"thread_id": thread_key}, "recursion_limit": RECURSION_LIMIT}
    if callbacks:
        cfg["callbacks"] = callbacks            # Langfuse CallbackHandler: span tool + generation LLM (CP6)
    return cfg


def text_of(m: BaseMessage) -> str:
    c = m.content
    if isinstance(c, str):
        return c.strip()
    return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in c).strip()


def turn_messages(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Các message từ tin nhắn NGƯỜI DÙNG gần nhất (bỏ qua câu nhắc tổng hợp của hệ thống)."""
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if isinstance(m, HumanMessage) and text_of(m) != NUDGE:
            return messages[i:]
    return messages


def last_user_message(messages: list[BaseMessage]) -> str:
    turn = turn_messages(messages)
    return text_of(turn[0]) if turn and isinstance(turn[0], HumanMessage) else ""


def summarize_turn(messages: list[BaseMessage]) -> dict[str, Any]:
    turn = turn_messages(messages)
    calls: list[str] = []
    for m in turn:
        if isinstance(m, AIMessage):
            for tc in m.tool_calls or []:
                if tc["name"] not in calls:
                    calls.append(tc["name"])
    denied = []
    for m in turn:
        if isinstance(m, ToolMessage) and text_of(m).startswith(DENY_PREFIX) and m.name not in denied:
            denied.append(m.name)
    answer = ""
    for m in reversed(turn):
        if isinstance(m, AIMessage) and not m.tool_calls and text_of(m):
            answer = text_of(m)
            break
    return {"tool_calls": calls, "denied_tools": denied, "answer": answer}


def pending_interrupts(state) -> list[dict]:
    return [i.value for t in (state.tasks or ()) for i in (t.interrupts or ())]
