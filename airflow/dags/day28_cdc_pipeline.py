"""DAG CDC: cdc_to_bronze (ShortCircuit) -> bronze_to_silver -> contract_check -> silver_to_gold -> publish. Mỗi phút."""
from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.python import PythonOperator, ShortCircuitOperator

from day28_client import call_step

with DAG(
    dag_id="day28_cdc_pipeline",
    schedule="* * * * *",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=False,
    dagrun_timeout=timedelta(minutes=10),
    default_args={"owner": "day28", "retries": 2, "retry_delay": timedelta(seconds=10)},
    tags=["day28", "cdc"],
) as dag:
    bronze = ShortCircuitOperator(task_id="cdc_to_bronze", python_callable=call_step, op_kwargs={"step": "bronze"})
    silver = PythonOperator(task_id="bronze_to_silver", python_callable=call_step, op_kwargs={"step": "silver"})
    contract = PythonOperator(task_id="contract_check", python_callable=call_step, op_kwargs={"step": "contract"})
    gold = PythonOperator(task_id="silver_to_gold", python_callable=call_step, op_kwargs={"step": "gold"})
    publish = PythonOperator(task_id="publish", python_callable=call_step, op_kwargs={"step": "publish"})

    bronze >> silver >> contract >> gold >> publish
