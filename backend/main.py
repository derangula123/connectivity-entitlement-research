from fastapi import FastAPI

app = FastAPI(
    title="Connectivity Entitlement Research Prototype",
    description=(
        "A research simulator for comparing centralized online quota "
        "enforcement, exclusive quota partitioning, and voucher-based "
        "delegation with periodic reconciliation."
    ),
    version="0.1.0",
)


@app.get("/")
def root():
    return {
        "message": "Connectivity Entitlement Research Prototype is running",
        "status": "ok",
    }


@app.get("/health")
def health_check():
    return {"status": "healthy"}