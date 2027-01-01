"""One env file -> a Modal secret of the same name in every account of the pool. Prints names, never values.

    python scripts/put_secret.py NAME FILE.env
"""
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parents[1] / "src"), str(Path(__file__).parent)]
import modal
from put_config import read_env

from rk.adapters.modal.modal_sandbox_provider import load_accounts

name, file = sys.argv[1], Path(sys.argv[2]).expanduser()
values = {k.removeprefix("export ").strip(): v.strip("'\"") for k, v in read_env(file).items() if v}
if not values:
    raise SystemExit(f"no values in {file}")
for i, a in enumerate(load_accounts(), 1):
    c = modal.Client.from_credentials(a.token_id, a.token_secret)
    modal.Secret.objects.delete(name, allow_missing=True, client=c)
    modal.Secret.objects.create(name, values, client=c)
    print(f"account {i}: {name} = {', '.join(values)}")
