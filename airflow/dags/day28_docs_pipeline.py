"""DAG tài liệu: docs_bronze (ShortCircuit) -> docs_silver -> docs_contract -> docs_embed (Qdrant). Mỗi 10 phút."""
from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.python import PythonOperator, ShortCircuitOperator

from day28_client import call_step

with DAG(
    dag_id="day28_docs_pipeline",
    schedule="*/10 * * * *",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=False,
    dagrun_timeout=timedelta(minutes=10),
    default_args={"owner": "day28", "retries": 2, "retry_delay": timedelta(seconds=15)},
    tags=["day28", "docs"],
) as dag:
    bronze = ShortCircuitOperator(task_id="docs_bronze", python_callable=call_step, op_kwargs={"step": "docs_bronze"})
    silver = PythonOperator(task_id="docs_silver", python_callable=call_step, op_kwargs={"step": "docs_silver"})
    contract = PythonOperator(task_id="docs_contract", python_callable=call_step, op_kwargs={"step": "docs_contract"})
    embed = PythonOperator(task_id="docs_embed", python_callable=call_step, op_kwargs={"step": "docs_embed"})

    bronze >> silver >> contract >> embed
