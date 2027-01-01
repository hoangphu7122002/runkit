"""One Modal app per endpoint: a web function that starts vLLM. No container runs until a request comes."""
from __future__ import annotations

import json

import modal
from modal import exception as mx

from ...core.endpoint.model.endpoint_spec import CPU, EMBED, MEMORY_GIB, EndpointSpec
from ...core.pool.model.sandbox import AccountDown
from .modal_sandbox_provider import ModalSandboxProvider
from .serve_body import PORT, serve

IMAGE = "rk-infer-vllm:v1"
START_S = 1200          # a first start may have to download the weights


def app_name(endpoint_id: str) -> str:
    return f"rk-serve-{endpoint_id}"


class ModalEndpointHost:
    def __init__(self, provider: ModalSandboxProvider):
        self.p = provider

    def deploy(self, account, endpoint_id, spec: EndpointSpec):
        c = self.p._c(account)
        # eager: no compiling before the first answer. That was half of a start (4B on L4, 1 Jan 2027), and one user does not
        # need the last bit of speed. args may turn it back on: --no-enforce-eager
        args = ["--enforce-eager", *(["--runner", "pooling"] if spec.kind == EMBED else []), *spec.args]
        app = modal.App(app_name(endpoint_id))
        # requires_proxy_auth: Modal refuses a stranger before any GPU starts. vLLM's own key would refuse too late
        fn = modal.concurrent(max_inputs=100)(modal.web_server(PORT, startup_timeout=START_S, requires_proxy_auth=True)(serve))
        try:
            app.function(name="serve", image=modal.Image.from_name(IMAGE, client=c), gpu=spec.gpu, cpu=CPU, memory=MEMORY_GIB * 1024,
                         min_containers=0, max_containers=1, scaledown_window=int(spec.idle_minutes * 60), timeout=3600, startup_timeout=START_S,
                         volumes={"/cache": modal.Volume.from_name("rk-models", create_if_missing=True, version=2, client=c)},
                         secrets=[modal.Secret.from_name("hf", client=c)], env={"RK_ENDPOINT": json.dumps({"model": spec.model, "args": args})})(fn)
            app.deploy(client=c)
            return modal.Function.from_name(app_name(endpoint_id), "serve", client=c).get_web_url()
        except mx.Error as e:
            raise AccountDown(f"{type(e).__name__}: {str(e)[:200]}") from None

    def remove(self, account, endpoint_id):
        c = self.p._c(account)
        try:
            modal.App.lookup(app_name(endpoint_id), client=c).stop(client=c)
        except mx.NotFoundError:
            pass
        except mx.Error as e:
            raise AccountDown(f"{type(e).__name__}: {str(e)[:200]}") from None

    def proxy_token(self, account) -> tuple[str, str]:
        """A new key for the endpoints of this account; its secret is shown only now."""
        m = modal.Workspace.from_context(client=self.p._c(account)).proxy_tokens
        t = m.create("rk-serve")
        m.allow(t.token_id, "main")         # a new one may enter no environment
        return t.token_id, t.token_secret
