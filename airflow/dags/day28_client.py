"""Gọi bước pipeline qua HTTP. Dữ liệu KHÔNG đi qua Airflow: mỗi task chỉ là một lời gọi idempotent.

422 (vi phạm contract) -> AirflowFailException: fail ngay, KHÔNG retry.
Lỗi khác (5xx, mạng) -> exception thường: Airflow retry theo default_args.
"""
from __future__ import annotations

import os

import requests
from airflow.exceptions import AirflowFailException
from airflow.models import Variable

PIPELINE_URL = os.environ.get("PIPELINE_URL", "http://pipeline:8000")


def call_step(step: str, **context):
    token = Variable.get("pipeline_token")          # che trong log nhờ AIRFLOW__CORE__SENSITIVE_VAR_CONN_NAMES
    r = requests.post(f"{PIPELINE_URL}/steps/{step}", json={"airflow_run_id": context["run_id"]},
                      headers={"Authorization": f"Bearer {token}"}, timeout=300)
    if r.status_code == 422:
        raise AirflowFailException(f"contract {step} không đạt: {r.text[:1500]}")
    if r.status_code >= 400:
        raise RuntimeError(f"pipeline {step} HTTP {r.status_code}: {r.text[:500]}")
    body = r.json()
    print(f"{step}: {body}")
    return bool(body.get("changed", True))           # ShortCircuitOperator: False -> bỏ qua các bước sau
