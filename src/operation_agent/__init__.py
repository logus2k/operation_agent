"""Operation Agent — the FACTORY's final stage (Deployment -> Operation).

Owns health monitoring + observability of the deployed service. v1 scope (agreed): HEALTH + UPTIME
only, with the endpoint INJECTED INTO THE APP (a generic /health route written into the built code,
like the Builder writes code), then committed and verified. It publishes code/operation.manifest.json
for the FACTORY Overview's Operation lane to read.
"""

__version__ = "0.1.0"
