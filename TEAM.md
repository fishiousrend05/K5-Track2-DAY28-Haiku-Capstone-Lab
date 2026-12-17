# TEAM

| Họ tên | MSSV | GitHub | Vai chính | Vai phụ |
|---|---|---|---|---|
| Nguyễn Đức Trọng | 2A202603644 | [fishiousrend05](https://github.com/fishiousrend05) | Toàn bộ (làm một người, labcoach cho phép) | Platform, Data, Gateway/Tools, Agent, Observability, Tích hợp/Báo cáo |

Làm một người nên một người đảm nhận mọi vai bên dưới, theo 7 chặng: CP1 core, CP2 dữ liệu và CDC, CP3 lakehouse, CP4 gateway/MCP/A2A, CP5 agent, CP6 quan sát, CP7 tích hợp và bàn giao. Mỗi chặng một nhánh `cpN-*`, gộp vào `main` bằng merge commit; thiết kế ở `docs/CPN-DESIGN.md`, bằng chứng ở `evidence/`.

Vai gợi ý (nhóm 3 người gộp bớt, nhóm 6 người tách riêng):
- **Platform**: compose, mạng, volume, healthcheck, `make up`, secret/env.
- **Data**: Postgres, dữ liệu mẫu, Debezium, Kafka, Airflow, Delta, contract, lineage, Qdrant.
- **Gateway/Tools**: LiteLLM, JWT/RBAC, 3 MCP server, A2A research agent.
- **Agent**: Agent API, bộ nhớ, duyệt người, idempotency, prompt, sandbox-runner.
- **Observability**: Prometheus, SLO, Grafana, Langfuse, bộ test chấp nhận.
- **Tích hợp/Báo cáo** (nhóm lớn): `make up`/`make test`, báo cáo, demo.
