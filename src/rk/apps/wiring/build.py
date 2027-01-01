"""Composition root: the only place that picks adapters."""
from __future__ import annotations

import time
from pathlib import Path

from ...core.job.model.job_spec import JobSpec  # noqa: F401  (re-export for the entry points)
from ...services.cache.impl.default_model_cache_manager import DefaultModelCacheManager
from ...services.job.impl.default_job_manager import DefaultJobManager
from ...services.pool.impl.default_pool_manager import DefaultPoolManager

# The worker travels inside the launch call: always the version of the code that launches it, nothing to publish.
WORKER = ["python", "-u", "-c", (Path(__file__).parents[1] / "worker" / "main.py").read_text()]


def build(provider, store, hub, notifier, clock=time.time, files=None, **cache):
    c = DefaultModelCacheManager(provider, store, hub, clock, [*WORKER, "warm"], **cache)
    p = DefaultPoolManager(provider, store, c, clock, notifier, [*WORKER, "run"])
    drop = {"drop_checkpoints": files.drop_checkpoints} if hasattr(files, "drop_checkpoints") else {}
    return DefaultJobManager(p, store, clock, notifier, **drop), p, c


def build_controller(provider, store, hub, notifier, files, clock=time.time, host=None, flows=None, **cache):
    """flows: {"flows", "runner", "places", "web_url"}; None = this gateway has no flows."""
    from ...services.cost.impl.default_cost_manager import DefaultCostManager
    from ..api.controllers.gateway_controller import GatewayController
    jobs, pool, models = build(provider, store, hub, notifier, clock, files, **cache)
    from ...services.endpoint.impl.default_endpoint_manager import DefaultEndpointManager
    ends = DefaultEndpointManager(host, provider, store, clock, notifier, models) if host else None
    cost = DefaultCostManager(jobs, pool, files, clock)
    fl = None
    if flows:
        from ...services.flow.impl.default_flow_manager import DefaultFlowManager
        fl = DefaultFlowManager(flows["flows"], jobs, pool, cost, flows["runner"], flows["places"], store, clock, notifier, flows.get("web_url", ""))
    return GatewayController(jobs, pool, models, cost, files, ends, fl)


def from_env():
    """Real adapters. RK_TABLE set: DynamoDB (what the Lambdas use); else state on S3, with nothing deployed."""
    import os

    from ...adapters.aws.dynamo_state_store import DynamoStateStore
    from ...adapters.aws.s3_run_files import S3RunFiles
    from ...adapters.aws.s3_state_store import S3StateStore
    from ...adapters.huggingface.hf_model_hub import HfModelHub
    from ...adapters.modal.modal_sandbox_provider import ModalSandboxProvider
    from ...adapters.telegram.telegram_notifier import TelegramNotifier
    bucket, owner = os.environ["RK_BUCKET"], os.environ.get("RK_OWNER") or os.environ.get("RK_TABLE") or "s3-state"
    store = DynamoStateStore(os.environ["RK_TABLE"]) if os.environ.get("RK_TABLE") else S3StateStore(bucket)
    from ...adapters.modal.modal_endpoint_host import ModalEndpointHost
    provider, kaggle = ModalSandboxProvider(owner=owner), kaggle_from_env(bucket, owner)
    host = ModalEndpointHost(provider)
    if kaggle:
        from ...adapters.composite.composite_sandbox_provider import CompositeSandboxProvider
        provider = CompositeSandboxProvider([provider, kaggle])
    return build_controller(provider, store, HfModelHub(), TelegramNotifier(), S3RunFiles(bucket), host=host, flows=flows_from_env(bucket))


def flows_from_env(bucket: str):
    import json
    import os
    prefix = os.environ.get("RK_FLOW_PREFIX")
    if not prefix:
        return None
    from ...adapters.aws.aws_places import AwsPlaces
    from ...adapters.aws.sfn_flow_runner import SfnFlowRunner
    from .flows import packed
    places = AwsPlaces(bucket, os.environ["RK_LIGHT"], json.loads(os.environ.get("RK_ECS") or "null"))
    return {"flows": packed(), "runner": SfnFlowRunner(prefix), "places": places, "web_url": os.environ.get("RK_WEB_URL", "")}


def kaggle_from_env(bucket: str, owner: str):
    """One Kaggle account, or None when it is not set up. Several accounts are against Kaggle's terms (docs/adr/0008)."""
    import os
    user, token = os.environ.get("KAGGLE_USERNAME"), os.environ.get("KAGGLE_API_TOKEN")
    if not user or not token:
        return None
    from ...adapters.aws.s3_run_access import S3RunAccess
    from ...adapters.aws.s3_run_files import S3RunFiles
    from ...adapters.kaggle.kaggle_api import KaggleApi
    from ...adapters.kaggle.kaggle_sandbox_provider import KaggleSandboxProvider
    pair = os.environ.get("RK_SIGNER_KEY_ID"), os.environ.get("RK_SIGNER_SECRET")
    access = S3RunAccess(bucket, key=pair if all(pair) else None)
    return KaggleSandboxProvider(KaggleApi(user, token), access, S3RunFiles(bucket, access.s3), owner,
                                 wait_hours=float(os.environ.get("RK_KAGGLE_WAIT_HOURS") or 6))
