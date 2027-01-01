import io
import subprocess
import tarfile

import pytest

from rk.apps.cli import bundle, commands
from rk.apps.cli.experiments import TEMPLATE, plan


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    for f, t in {"a.py": "1", ".gitignore": "data/\n", "data/big": "x", ".env": "K=1", ".env.example": "K=", "conf/prod.env": "s", "secrets/k": "s",
                 "x/secrets/k": "s", "key.pem": "s", "aws_credentials": "s", "gpu.yaml": TEMPLATE, "exp/B1.yaml": "lr: 1\ngpu_job: {max_hours: 2, gpu: L4}\n"}.items():
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True); (tmp_path / f).write_text(t)
    return tmp_path


def test_bundle_has_no_secret_and_no_ignored_file(repo):
    subprocess.run(["git", "add", "-Af"], cwd=repo, check=True)      # even when somebody committed them
    subprocess.run(["git", "rm", "-q", "--cached", "data/big"], cwd=repo, check=True)
    key, data, files = bundle.make(repo)
    names = tarfile.open(fileobj=io.BytesIO(data)).getnames()
    assert sorted(names) == files == [".env.example", ".gitignore", "a.py", "exp/B1.yaml", "gpu.yaml"]


def test_bundle_key_follows_the_content(repo):
    k = bundle.make(repo)[0]; (repo / "a.py").touch(); assert bundle.make(repo)[0] == k
    (repo / "a.py").write_text("2"); assert bundle.make(repo)[0] != k


def test_plan_merges_profile_experiment_and_flags(repo):
    p = plan(repo, "exp/B1.yaml"); s = p["spec"]
    assert (s.name, s.hours, s.gpu, s.image, s.command) == ("B1", 2, ["L4"], "train-torch:v1", "python -m src.train --config exp/B1.yaml")
    assert plan(repo, "exp/B1.yaml", over={"hours": 1, "gpu": None})["spec"].hours == 1
    for bad in (("nope.yaml", ""), ("exp/B1.yaml", "nope")):
        with pytest.raises(ValueError): plan(repo, *bad)


def test_every_command_parses():
    import argparse
    ap = argparse.ArgumentParser(); fn = commands.parser(ap.add_subparsers(dest="cmd"))
    for line in ("go a.yaml b.yaml -y --gpu L4,L40S --hours 2", "cost a.yaml --gpu L4", "ps -a", "log j -f", "stop a b", "resume j --hours 1", "rerun j",
                 "results", "pull j out -y", "shell j", "models --pin a/b", "capacity", "watch --once", "images train-trl", "init"):
        assert ap.parse_args(line.split()).cmd in fn


def test_images_without_names_only_lists(monkeypatch, capsys):
    from argparse import Namespace

    from rk.apps.cli import publish_images
    built = []
    monkeypatch.setattr(publish_images, "main", lambda names: built.append(names) or 0)
    commands.cmd_images(Namespace(names=[], all=False))
    assert not built and "train-torch:" in capsys.readouterr().out
    commands.cmd_images(Namespace(names=[], all=True))
    assert built == [[]]
