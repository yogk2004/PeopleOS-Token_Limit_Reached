"""Mock back-office APIs (IT assets, access cards, directory, payroll, ticketing).

Placeholder: the full mock set with fault injection is written in Phase 2.
"""

from fastapi import FastAPI

app = FastAPI(title="PeopleOS mock back-office APIs")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
