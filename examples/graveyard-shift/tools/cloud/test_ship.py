#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# test_ship.py
# Purpose : Exam for tools/cloud/ship.py and the OpenTofu modules: the plan / apply / destroy guardrails against a
#           stand-in tofu (offline, no account), the itch.io push against a stand-in butler (no login), and, when
#           OpenTofu is installed, every module and every generated deployment through the real `tofu validate` and
#           `tofu fmt -check`.
# Usage   : python tools/cloud/test_ship.py          (TOFU_BIN or tofu on PATH turns on the real-OpenTofu cases;
#                                                      their first run downloads the five providers)
# Exit    : 0 all pass, 1 a case failed
# Notes   : Standard library only. Each case copies ship.py, the modules and publish_check.py into a temporary game
#           folder, so the deploy/ folders it writes never land in the project. Nothing here logs in anywhere.
# Authored: Written with Claude (Opus 5.5, claude-opus-5-5)
# Updated : 2026-11-13 with Claude (Opus 5.5, claude-opus-5-5): --target itch (#86) against a stand-in butler: the
#           push command, channel, version source, dry run, login by presence, and that the key never shows
# Updated : 2026-11-14 with Claude (Opus 5.5, claude-opus-5-5): a relative --site reaches butler as the scanned folder
# Updated : 2026-11-17 with Claude (Opus 5.5, claude-opus-5-5): --target steam (#86) against a stand-in steamcmd: the
#           app build VDF, the dry run, the preview, the default-branch and steam_appid.txt guardrails, closed stdin
# Updated : 2026-12-23 with Claude (Sonnet 5.5, claude-sonnet-5-5): exams for #320 and #326
# Updated : 2026-12-23 with Claude (Sonnet 5.5, claude-sonnet-5-5): secret-shaped test values are built from pieces (#321)
# Updated : 2026-12-23 with Claude (Sonnet 5.5, claude-sonnet-5-5): exams for #324
# Updated : 2026-12-23 with Claude (Sonnet 5.5, claude-sonnet-5-5): exam for #325
# ---------------------------------------------------------------------------
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
TOFU = os.environ.get("TOFU_BIN") or shutil.which("tofu")
TARGETS = ("aws", "azure", "gcp", "linode", "do")
ALL_OPTS = ["--alert-email", "me@example.com", "--project", "p1", "--billing-account", "000000-000000-000000"]


class FakeTofu:
    """Stands in for OpenTofu: records each call and acts out init, validate, plan, show, apply, output, destroy and
    state list on the deploy folder, the way the real one leaves files behind."""

    def __init__(self, plan_rc=0, plan_out="", destroy_leaves=(), show_out=None, outputs=None, apply_rc=0,
                 apply_makes=True):
        self.apply_rc, self.apply_makes = apply_rc, apply_makes     # a failing apply: with or without resources made
        self.calls = []
        self.plan_rc, self.plan_out, self.destroy_leaves = plan_rc, plan_out, list(destroy_leaves)
        self.show_out = show_out
        self.outputs = outputs or {"url": {"value": "https://d111.cloudfront.net/"}}
        self.destroyed_with = None          # the terraform.tfvars.json destroy ran with

    def __call__(self, exe, deploy, *args, capture=True):
        self.calls.append(args[0] if args[0] != "state" else "state list")
        cmd = args[0]
        if cmd == "plan":
            (deploy / "plan.tfplan").write_bytes(b"plan v1")    # the real one writes even when it then fails
            return self.plan_rc, self.plan_out
        if cmd == "show":
            if self.show_out is not None:
                return self.show_out
            return 0, json.dumps({"resource_changes": [
                {"address": "module.deploy.aws_s3_bucket.site", "change": {"actions": ["create"]}},
                {"address": "module.deploy.aws_budgets_budget.deploy", "change": {"actions": ["create"]}}]})
        if cmd == "apply":
            if self.apply_makes:
                (deploy / "terraform.tfstate").write_text('{"resources": [1]}', encoding="utf-8")
            return self.apply_rc, "Apply complete!" if self.apply_rc == 0 else "Error: quota exceeded"
        if cmd == "output":
            return 0, json.dumps(self.outputs)
        if cmd == "destroy":
            tfvars = deploy / "terraform.tfvars.json"
            self.destroyed_with = json.loads(tfvars.read_text(encoding="utf-8")) if tfvars.is_file() else None
            return 0, "Destroy complete!"
        if cmd == "state":
            return 0, "\n".join(self.destroy_leaves)
        return 0, ""


class Game:
    """A temporary game folder holding the kit's cloud tool, with a web build in site/."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        tools = self.root / "tools"
        shutil.copytree(HERE, tools / "cloud", ignore=shutil.ignore_patterns("__pycache__", ".terraform*", "test_*"))
        shutil.copy2(TOOLS / "publish_check.py", tools / "publish_check.py")
        (self.root / ".game-kit.json").write_text(json.dumps({"slug": "ship_test", "game_name": "Ship Test"}),
                                                  encoding="utf-8")
        self.site = self.root / "site"
        self.site.mkdir()
        (self.site / "index.html").write_text("<html>hi</html>\n", encoding="utf-8")
        spec = importlib.util.spec_from_file_location("ship_under_test", tools / "cloud" / "ship.py")
        self.ship = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.ship)

    def run(self, *argv, fake=None):
        if fake is not None:
            self.ship.tofu = fake
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = self.ship.main([*map(str, argv), "--tofu", "tofu-stand-in"])
        return code, out.getvalue()

    def deploy(self, name):
        return self.root / "deploy" / name


class ShipGuardrails(unittest.TestCase):
    def setUp(self):
        self.g = Game()
        self.fake = FakeTofu()

    def tearDown(self):
        self.g.tmp.cleanup()

    def plan(self, *extra, fake=None):
        return self.g.run("--target", "aws", "--kind", "static", "--plan", "--site", self.g.site,
                          "--alert-email", "me@example.com", *extra, fake=fake or self.fake)

    def test_plan_writes_the_deployment_and_lists_what_it_makes(self):
        code, out = self.plan()
        self.assertEqual(code, 0, out)
        d = self.g.deploy("aws-static")
        main = (d / "main.tf").read_text(encoding="utf-8")
        self.assertIn('source = "../../tools/cloud/modules/aws/static"', main)
        self.assertIn('"game-kit" = "ship-test"', main)
        inputs = json.loads((d / "terraform.tfvars.json").read_text(encoding="utf-8"))
        self.assertEqual(inputs["name"], "ship-test")
        self.assertEqual(inputs["budget_usd"], 10)
        self.assertEqual(self.fake.calls, ["init", "validate", "plan", "show"])
        self.assertIn("+ module.deploy.aws_s3_bucket.site", out)
        self.assertIn("cost: not estimated here", out)

    def test_a_token_in_a_big_bundle_is_found_not_skipped(self):
        """#320: a file over 2 MB (a minified bundle) is scanned, not waved through as clean."""
        big = self.g.site / "big.js"
        big.write_text('const k = "ghp_' + "a" * 36 + '";\n' + "a=1;\n" * 600_000, encoding="utf-8")
        self.assertGreater(big.stat().st_size, 2 * 2**20)
        code, out = self.plan()
        self.assertEqual(code, 1, out)
        self.assertIn("big.js line 1: looks like a GitHub token", out)

    def test_a_text_file_too_big_to_scan_is_refused_and_a_binary_is_not(self):
        """#320: past the scan cap a text file is a reason to refuse (it would go up unchecked); a binary one is not."""
        (self.g.site / "dump.json").write_text("a=1;\n" * 500_000, encoding="utf-8")        # 3 MB of text
        with unittest.mock.patch.object(self.g.ship.publish_check, "SHIP_TEXT_SCAN", 2**20):
            code, out = self.plan()
            self.assertEqual(code, 1, out)
            self.assertIn("dump.json: a text file over 1 MB, too big to scan for tokens", out)
            (self.g.site / "dump.json").unlink()
            (self.g.site / "data.bin").write_bytes(b"\0" * 3_000_000)
            self.assertEqual(self.plan()[0], 0)

    def test_no_credential_ever_reaches_a_written_file(self):
        secret = "wJalrXUtnFEMI" + "-K7MDENG-bPxRfiCYEXAMPLEKEY"  # built from pieces: no secret-shaped literal sits in the file for a scanner to flag (#321)
        with unittest.mock.patch.dict(os.environ, {"AWS_SECRET_ACCESS_KEY": secret, "DIGITALOCEAN_TOKEN": secret,
                                                   "LINODE_TOKEN": secret}):
            self.assertEqual(self.plan()[0], 0)
            self.assertEqual(self.g.run("--target", "do", "--kind", "container", "--plan", "--image",
                                        "me/server:1", "--port", 8080, fake=self.fake)[0], 0)
        for f in (self.g.root / "deploy").rglob("*"):
            if f.is_file():
                self.assertNotIn(secret, f.read_text(encoding="utf-8", errors="replace"), f)

    def test_a_site_holding_secrets_is_refused_before_any_tofu_call(self):
        (self.g.site / ".env").write_text("X=1\n", encoding="utf-8")
        (self.g.site / "config.js").write_text('const k = "ghp_' + "a" * 36 + '";\n', encoding="utf-8")
        code, out = self.plan()
        self.assertEqual(code, 1, out)
        self.assertIn(".env: a secret-type file", out)
        self.assertIn("config.js line 1: looks like a GitHub token", out)
        self.assertEqual(self.fake.calls, [])

    def test_a_site_without_index_html_is_refused(self):
        (self.g.site / "index.html").unlink()
        code, out = self.plan()
        self.assertEqual(code, 1, out)
        self.assertIn("no index.html", out)

    def test_apply_needs_the_unchanged_plan(self):
        code, out = self.g.run("--target", "aws", "--kind", "static", "--apply", "--yes", fake=self.fake)
        self.assertEqual(code, 1, out)
        self.assertIn("no plan to apply", out)
        self.assertEqual(self.plan()[0], 0)
        # what goes up is the copy taken at plan time (deploy/<target>-<kind>/site): changing it refuses the apply
        (self.g.deploy("aws-static") / "site" / "index.html").write_text("<html>changed</html>\n", encoding="utf-8")
        code, out = self.g.run("--target", "aws", "--kind", "static", "--apply", "--yes", fake=self.fake)
        self.assertEqual(code, 1, out)
        self.assertIn("the site copy changed since the plan", out)
        self.assertEqual(self.plan()[0], 0)
        (self.g.deploy("aws-static") / "plan.tfplan").write_bytes(b"someone else's plan")
        code, out = self.g.run("--target", "aws", "--kind", "static", "--apply", "--yes", fake=self.fake)
        self.assertEqual(code, 1, out)
        self.assertIn("plan.tfplan changed", out)
        self.assertNotIn("apply", self.fake.calls)

    def test_apply_runs_the_plan_once_and_prints_the_url(self):
        self.assertEqual(self.plan()[0], 0)
        code, out = self.g.run("--target", "aws", "--kind", "static", "--apply", "--yes", fake=self.fake)
        self.assertEqual(code, 0, out)
        self.assertIn("is up: https://d111.cloudfront.net/", out)
        self.assertIn("never commit it", out)
        code, out = self.g.run("--target", "aws", "--kind", "static", "--apply", "--yes", fake=self.fake)
        self.assertEqual(code, 1, out)                          # the plan was used up
        self.assertEqual(self.fake.calls.count("apply"), 1)

    def test_apply_and_destroy_never_go_ahead_unasked(self):
        self.assertEqual(self.plan()[0], 0)
        with unittest.mock.patch.object(sys, "stdin", io.StringIO("")):
            code, out = self.g.run("--target", "aws", "--kind", "static", "--apply", fake=self.fake)
            self.assertEqual(code, 2, out)
            self.assertIn("pass --yes", out)
            (self.g.deploy("aws-static") / "terraform.tfstate").write_text("{}", encoding="utf-8")
            code, out = self.g.run("--target", "aws", "--kind", "static", "--destroy", fake=self.fake)
            self.assertEqual(code, 2, out)
        self.assertNotIn("apply", self.fake.calls)
        self.assertNotIn("destroy", self.fake.calls)

    def test_destroy_checks_that_nothing_is_left(self):
        code, out = self.g.run("--target", "aws", "--kind", "static", "--destroy", "--yes", fake=self.fake)
        self.assertEqual(code, 1, out)
        self.assertIn("game-kit=ship-test tag", out)               # no state: say how to find leftovers
        d = self.g.deploy("aws-static")
        d.mkdir(parents=True)
        (d / "terraform.tfstate").write_text("{}", encoding="utf-8")
        code, out = self.g.run("--target", "aws", "--kind", "static", "--destroy", "--yes", fake=self.fake)
        self.assertEqual(code, 0, out)
        self.assertIn("the state is empty", out)
        left = FakeTofu(destroy_leaves=["module.deploy.aws_s3_bucket.site"])
        code, out = self.g.run("--target", "aws", "--kind", "static", "--destroy", "--yes", fake=left)
        self.assertEqual(code, 1, out)
        self.assertIn("still lists", out)

    def test_every_deployment_has_a_budget_or_says_it_cannot(self):
        code, out = self.g.run("--target", "aws", "--kind", "static", "--plan", "--site", self.g.site, fake=self.fake)
        self.assertEqual(code, 2, out)
        self.assertIn("needs --alert-email", out)
        for target in ("linode", "do"):
            with self.subTest(target=target):
                code, out = self.g.run("--target", target, "--kind", "static", "--plan", "--site", self.g.site,
                                       fake=self.fake)
                self.assertEqual(code, 0, out)
                self.assertIn("has no budget API", out)

    def test_target_specific_options_are_required(self):
        code, out = self.g.run("--target", "gcp", "--kind", "static", "--plan", "--site", self.g.site,
                               "--alert-email", "me@example.com", fake=self.fake)
        self.assertEqual(code, 2, out)
        self.assertIn("--project and --billing-account", out)
        code, out = self.g.run("--target", "linode", "--kind", "container", "--plan", "--image", "me/s:1",
                               "--port", 80, fake=self.fake)
        self.assertEqual(code, 2, out)
        self.assertIn("needs --domain", out)
        code, out = self.g.run("--target", "aws", "--kind", "container", "--plan", "--alert-email", "me@example.com",
                               fake=self.fake)
        self.assertEqual(code, 2, out)
        self.assertEqual(self.fake.calls, [])

    def test_image_references_for_digitalocean(self):
        split = self.g.ship.split_image
        self.assertEqual(split("me/server:1.2"), ("DOCKER_HUB", "me", "server", "1.2"))
        self.assertEqual(split("docker.io/me/server"), ("DOCKER_HUB", "me", "server", "latest"))
        self.assertEqual(split("ghcr.io/team/game-server:v3"), ("GHCR", "team", "game-server", "v3"))
        with self.assertRaises(self.g.ship.ToolError):
            split("registry.example.com:5000/x/y:1")

    def test_a_failed_plan_leaves_nothing_to_apply_and_names_the_login(self):
        fake = FakeTofu(plan_rc=1, plan_out="Error: No valid credential sources found")
        code, out = self.plan(fake=fake)
        self.assertEqual(code, 1, out)
        self.assertIn("Log in for aws first", out)
        self.assertFalse((self.g.deploy("aws-static") / "plan.tfplan").exists())
        self.assertFalse((self.g.deploy("aws-static") / "ship.json").exists())

    # ---- second-model review of the cloud lane ----
    def test_a_plan_nobody_can_read_is_not_applied(self):
        for show in ((1, "Error: plan file corrupt"), (0, "not json"), (0, "{}")):
            with self.subTest(show=show):
                code, out = self.plan(fake=FakeTofu(show_out=show))
                self.assertEqual(code, 1, out)
                self.assertIn("could not read the plan", out)
                self.assertFalse((self.g.deploy("aws-static") / "plan.tfplan").exists())

    def test_the_site_is_published_from_the_copy_that_was_scanned(self):
        self.assertEqual(self.plan()[0], 0)
        copy = self.g.deploy("aws-static") / "site"
        self.assertTrue((copy / "index.html").is_file())
        inputs = json.loads((self.g.deploy("aws-static") / "terraform.tfvars.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(inputs["site_dir"]), copy)
        # a build running alongside writes a token into the original: the copy, scanned and planned, is what goes up
        (self.g.site / "config.js").write_text('const k = "ghp_' + "a" * 36 + '";\n', encoding="utf-8")
        self.assertFalse((copy / "config.js").exists())
        code, out = self.g.run("--target", "aws", "--kind", "static", "--apply", "--yes", fake=self.fake)
        self.assertEqual(code, 0, out)
        # the copy itself is guarded by its digest
        self.assertEqual(self.plan()[0], 1)                     # the token is in the original now: refused
        (self.g.site / "config.js").unlink()
        self.assertEqual(self.plan()[0], 0)
        (copy / "extra.js").write_text("x\n", encoding="utf-8")
        code, out = self.g.run("--target", "aws", "--kind", "static", "--apply", "--yes", fake=self.fake)
        self.assertEqual(code, 1, out)
        self.assertIn("the site copy changed since the plan", out)

    def test_destroy_uses_the_applied_configuration(self):
        fake = FakeTofu()
        self.assertEqual(self.g.run("--target", "aws", "--kind", "container", "--plan", "--image", "me/s:1",
                                    "--port", 80, "--alert-email", "me@example.com", fake=fake)[0], 0)
        self.assertEqual(self.g.run("--target", "aws", "--kind", "container", "--apply", "--yes", fake=fake)[0], 0)
        # a later check with another budget rewrites the deployment without applying it
        self.assertEqual(self.g.run("--target", "aws", "--kind", "container", "--check", "--image", "me/s:2",
                                    "--port", 80, "--alert-email", "me@example.com", "--budget", 99, fake=fake)[0], 0)
        code, out = self.g.run("--target", "aws", "--kind", "container", "--destroy", "--yes", fake=fake)
        self.assertEqual(code, 0, out)
        self.assertIn("destroy uses the applied", out)
        self.assertEqual(fake.destroyed_with["image"], "me/s:1")
        self.assertEqual(fake.destroyed_with["budget_usd"], 10)

    def run_container(self, step, image, fake, *extra):
        """One container step for the destroy exams: --plan and --check take the image, the others take no options."""
        opts = ("--image", image, "--port", 80, "--alert-email", "me@example.com") if step in ("--plan", "--check") \
            else ()
        return self.g.run("--target", "aws", "--kind", "container", step, *opts, *extra, fake=fake)

    def test_destroy_after_a_failed_first_apply_uses_the_inputs_that_apply_had(self):
        """#324: a first apply that failed after making resources recorded nothing, so a later --check with other
        inputs rewrote main.tf and destroy ran against the wrong configuration."""
        failing = FakeTofu(apply_rc=1)                   # fails, but leaves a state with a resource in it
        self.assertEqual(self.run_container("--plan", "me/s:1", failing)[0], 0)
        self.assertEqual(self.run_container("--apply", "me/s:1", failing, "--yes")[0], 1)
        self.assertEqual(self.run_container("--check", "me/s:2", failing)[0], 0)
        fake = FakeTofu()
        code, out = self.run_container("--destroy", "me/s:2", fake, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.destroyed_with["image"], "me/s:1")

    def test_a_failed_second_apply_does_not_replace_what_destroy_uses(self):
        """#324, the other way round: recording the inputs before every apply would point destroy at the second
        apply's inputs although the state is still the first one's."""
        ok = FakeTofu()
        self.assertEqual(self.run_container("--plan", "me/s:1", ok)[0], 0)
        self.assertEqual(self.run_container("--apply", "me/s:1", ok, "--yes")[0], 0)
        failing = FakeTofu(apply_rc=1, apply_makes=False)           # fails before changing anything
        self.assertEqual(self.run_container("--plan", "me/s:2", failing)[0], 0)
        self.assertEqual(self.run_container("--apply", "me/s:2", failing, "--yes")[0], 1)
        fake = FakeTofu()
        code, out = self.run_container("--destroy", "me/s:2", fake, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.destroyed_with["image"], "me/s:1")

    def test_a_first_apply_that_made_nothing_leaves_no_record(self):
        failing = FakeTofu(apply_rc=1, apply_makes=False)
        self.assertEqual(self.run_container("--plan", "me/s:1", failing)[0], 0)
        self.assertEqual(self.run_container("--apply", "me/s:1", failing, "--yes")[0], 1)
        self.assertEqual(sorted(p.name for p in self.g.deploy("aws-container").glob("applied.*")), [])
        code, out = self.run_container("--destroy", "me/s:1", FakeTofu(), "--yes")
        self.assertEqual(code, 1, out)
        self.assertIn("no state", out)

    def test_a_site_that_holds_or_lies_in_deploy_is_refused(self):
        """#325: --site <the project root> passed the index.html check, then the copy into deploy/ recursed into
        itself until Python gave up, leaving a folder tree hundreds of levels deep."""
        (self.g.root / "index.html").write_text("<html>hi</html>\n", encoding="utf-8")      # a web game's own root
        args = ("--target", "aws", "--kind", "static", "--check", "--alert-email", "me@example.com")
        code, out = self.g.run(*args, "--site", self.g.root, fake=self.fake)
        self.assertEqual(code, 2, out)
        self.assertIn("holds or lies in deploy/", out)
        self.assertFalse(self.g.deploy("aws-static").exists(), "nothing was written or copied")
        self.assertEqual(self.g.run(*args, "--site", self.g.site, fake=self.fake)[0], 0)      # a build folder is fine
        for inside in (self.g.root / "deploy", self.g.deploy("aws-static"), self.g.deploy("aws-static") / "site"):
            code, out = self.g.run(*args, "--site", inside, fake=self.fake)
            self.assertEqual(code, 2, f"{inside}: {out}")
        self.assertTrue((self.g.deploy("aws-static") / "site" / "index.html").is_file(), "the copy was not deleted")

    def test_digitalocean_names_regions_per_product(self):
        self.assertEqual(self.g.run("--target", "do", "--kind", "container", "--check", "--image", "me/s:1",
                                    "--port", 80, fake=self.fake)[0], 0)
        self.assertEqual(json.loads((self.g.deploy("do-container") / "terraform.tfvars.json")
                                    .read_text(encoding="utf-8"))["region"], "nyc")
        self.assertEqual(self.g.run("--target", "do", "--kind", "static", "--check", "--site", self.g.site,
                                    fake=self.fake)[0], 0)
        self.assertEqual(json.loads((self.g.deploy("do-static") / "terraform.tfvars.json")
                                    .read_text(encoding="utf-8"))["region"], "nyc3")

    def test_a_linode_server_prints_the_address_its_domain_needs(self):
        fake = FakeTofu(outputs={"url": {"value": "https://game.example.com/"}, "address": {"value": "192.0.2.7"}})
        args = ("--target", "linode", "--kind", "container")
        self.assertEqual(self.g.run(*args, "--plan", "--image", "me/s:1", "--port", 80, "--domain",
                                    "game.example.com", fake=fake)[0], 0)
        self.assertIn('output "address"', (self.g.deploy("linode-container") / "main.tf").read_text(encoding="utf-8"))
        code, out = self.g.run(*args, "--apply", "--yes", fake=fake)
        self.assertEqual(code, 0, out)
        self.assertIn("A record at 192.0.2.7", out)

    def test_no_opentofu_is_an_environment_problem(self):
        with unittest.mock.patch.dict(os.environ, {"TOFU_BIN": ""}), \
                unittest.mock.patch.object(self.g.ship.shutil, "which", lambda name: None):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = self.g.ship.main(["--target", "aws", "--kind", "static", "--check", "--site", str(self.g.site),
                                         "--alert-email", "me@example.com"])
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("OpenTofu not found", out.getvalue())


# ---- #86: itch.io with butler --------------------------------------------------------------
FAKE_KEY = "itch-key-" + "Q" * 30                     # a stand-in key value that must never show up anywhere
STAND_IN = '''import json, os, sys
with open(os.environ["FAKE_BUTLER_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "key_set": bool(os.environ.get("BUTLER_API_KEY"))}) + "\\n")
sys.exit(int(os.environ.get("FAKE_BUTLER_RC", "0")))
'''


class FakeButler:
    """Stands in for ship.butler(): records each argument list and whether the key reached butler's environment."""

    def __init__(self, rc=0):
        self.calls, self.rc = [], rc

    def __call__(self, exe, args, capture=False):
        self.calls.append(list(args))
        return self.rc, ""


class ItchPush(unittest.TestCase):
    """ship.py --target itch: the butler command, its channel and version, the dry run, the guardrails."""

    def setUp(self):
        self.g = Game()
        meta = {"slug": "ship_test", "game_name": "Ship Test", "engine": "godot"}
        (self.g.root / ".game-kit.json").write_text(json.dumps(meta), encoding="utf-8")
        (self.g.root / "project.godot").write_text('[application]\nconfig/name="Ship Test"\nconfig/version="0.4.1"\n',
                                                   encoding="utf-8")
        self.bin = self.g.root / "bin"
        self.bin.mkdir()
        self.butler_exe = self.bin / ("butler.exe" if os.name == "nt" else "butler")
        self.butler_exe.write_text("not run: ship.butler is patched\n", encoding="utf-8")
        self.fake = FakeButler()
        self.env = unittest.mock.patch.dict(os.environ, {"BUTLER_BIN": str(self.butler_exe),
                                                         "BUTLER_API_KEY": FAKE_KEY})
        self.env.start()
        self.no_creds = unittest.mock.patch.object(self.g.ship, "BUTLER_CREDS", (self.g.root / "no-creds",))
        self.no_creds.start()

    def tearDown(self):
        self.no_creds.stop()
        self.env.stop()
        self.g.tmp.cleanup()

    def itch(self, *argv, fake=None):
        self.g.ship.butler = fake or self.fake
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = self.g.ship.main(["--target", "itch", *map(str, argv)])
        text = out.getvalue()
        self.assertNotIn(FAKE_KEY, text)                    # never the key, whatever happened
        return code, text

    def desktop_build(self):
        d = self.g.root / "build" / "windows"
        d.mkdir(parents=True)
        (d / "game.exe").write_bytes(b"MZ\0\0fake")
        return d

    def test_a_web_build_pushes_to_html5_with_the_engines_version(self):
        code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.calls, [["push", str(self.g.site), "someone/ship-test:html5",
                                            "--userversion", "0.4.1"]])
        self.assertIn("version: 0.4.1 (from project.godot)", out)
        self.assertIn("playable in the browser", out)
        self.assertIn("--status", out)                      # how to see what itch.io did with it

    def test_a_desktop_build_names_its_channel_and_butler_tags_the_platform(self):
        d = self.desktop_build()
        code, out = self.itch("--project", "someone/ship-test", "--site", d, "--yes")
        self.assertEqual(code, 2, out)                      # no index.html: no default channel
        self.assertIn("--channel is needed", out)
        code, out = self.itch("--project", "someone/ship-test", "--site", d, "--channel", "windows-beta",
                              "--userversion", "1.2.0-rc.1", "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.calls, [["push", str(d), "someone/ship-test:windows-beta",
                                            "--userversion", "1.2.0-rc.1"]])
        self.assertIn("butler tags it windows", out)
        self.assertEqual(self.g.ship.itch_platforms("win-linux-mac-stable"), ["windows", "linux", "mac"])
        self.assertEqual(self.g.ship.itch_platforms("osx-bonus"), ["mac"])
        self.assertEqual(self.g.ship.itch_platforms("html5"), [])

    def test_the_dry_run_prints_the_command_and_runs_nothing(self):
        with unittest.mock.patch.dict(os.environ, {"BUTLER_API_KEY": ""}):
            code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site, "--dry-run")
        self.assertEqual(code, 0, out)                      # a dry run needs no login
        self.assertEqual(self.fake.calls, [])
        self.assertIn("would run: ", out)
        self.assertIn("push", out.split("would run: ")[1])
        self.assertIn("someone/ship-test:html5 --userversion 0.4.1", out)
        self.assertIn("[WARN] login: none yet", out)
        self.assertIn("nothing was uploaded", out)
        code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site, "--dry-run")
        self.assertIn(f"login: {self.g.ship.BUTLER_KEY_ENV} (present; never read here)", out)

    def test_no_butler_is_an_environment_problem_that_says_how_to_install_it(self):
        with unittest.mock.patch.dict(os.environ, {"BUTLER_BIN": ""}), \
                unittest.mock.patch.object(self.g.ship.shutil, "which", lambda name: None):
            code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site, "--dry-run")
        self.assertEqual(code, 2, out)
        self.assertIn("butler not found", out)
        self.assertIn("itchio.itch.io/butler", out)
        with unittest.mock.patch.dict(os.environ, {"BUTLER_BIN": str(self.bin / "gone")}):
            code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site, "--dry-run")
        self.assertEqual(code, 2, out)
        self.assertEqual(self.fake.calls, [])

    def test_butler_on_path_is_found(self):
        with unittest.mock.patch.dict(os.environ, {"BUTLER_BIN": ""}), \
                unittest.mock.patch.object(self.g.ship.shutil, "which",
                                           lambda name: str(self.butler_exe) if name == "butler" else None):
            code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site, "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn(f"butler: {self.butler_exe}", out)

    def test_no_login_stops_a_push_but_butler_login_counts(self):
        with unittest.mock.patch.dict(os.environ, {"BUTLER_API_KEY": ""}):
            code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site, "--yes")
            self.assertEqual(code, 2, out)
            self.assertIn("no itch.io login", out)
            self.assertIn("butler login", out)
            self.assertEqual(self.fake.calls, [])
            creds = self.g.root / "butler_creds"            # what `butler login` leaves: present, never opened
            creds.write_text("a saved key\n", encoding="utf-8")
            with unittest.mock.patch.object(self.g.ship, "BUTLER_CREDS", (creds,)):
                code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site, "--yes")
            self.assertEqual(code, 0, out)
            self.assertNotIn("a saved key", out)

    def test_bad_projects_channels_and_folders_are_usage_errors(self):
        cases = [(["--project", "ship-test", "--site", self.g.site], "must be user/game"),
                 (["--project", "Someone/Ship-Test", "--site", self.g.site], "lower case"),
                 (["--project", "someone/ship-test:html5", "--site", self.g.site], "not after a colon"),
                 (["--site", self.g.site], "needs --project"),
                 (["--project", "someone/ship-test"], "needs --site"),
                 (["--project", "someone/ship-test", "--site", self.g.root / "nope"], "no such folder"),
                 (["--project", "someone/ship-test", "--site", self.g.site, "--channel", "Windows"], "--channel"),
                 (["--project", "someone/ship-test", "--site", self.g.site, "--userversion", "1 2"], "--userversion"),
                 (["--project", "someone/ship-test", "--site", self.g.site, "--plan"], "OpenTofu targets"),
                 (["--project", "someone/ship-test", "--site", self.g.site, "--kind", "container"], "not a container")]
        empty = self.g.root / "empty"
        empty.mkdir()
        cases.append((["--project", "someone/ship-test", "--site", empty, "--channel", "linux"], "is empty"))
        cases.append((["--project", "someone/ship-test", "--site", self.desktop_build(), "--channel", "html5"],
                      "has no index.html"))
        for argv, needle in cases:
            with self.subTest(argv=argv[-2:]):
                code, out = self.itch(*argv, *([] if "--plan" in argv else ["--dry-run"]))
                self.assertEqual(code, 2, out)
                self.assertIn(needle, out)
        self.assertEqual(self.fake.calls, [])

    def test_a_relative_site_pushes_the_folder_that_was_scanned(self):
        """butler runs in the game's root, so a --site relative to another folder must reach it as the folder the
        checks scanned, not a same-named one under the root (that one was never scanned for secrets)."""
        work = self.g.root / "elsewhere"
        (work / "site").mkdir(parents=True)
        (work / "site" / "index.html").write_text("<html>scanned</html>\n", encoding="utf-8")
        old = os.getcwd()
        os.chdir(work)
        try:
            code, out = self.itch("--project", "someone/ship-test", "--site", "site", "--yes")
        finally:
            os.chdir(old)
        self.assertEqual(code, 0, out)
        pushed = Path(self.fake.calls[0][1])
        self.assertTrue(pushed.is_absolute(), pushed)
        self.assertEqual(pushed.resolve(), (work / "site").resolve())   # resolve: a temp dir behind a link (macOS)

    def test_a_build_holding_secrets_is_refused(self):
        (self.g.site / ".env").write_text("X=1\n", encoding="utf-8")
        code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site, "--dry-run")
        self.assertEqual(code, 1, out)
        self.assertIn(".env: a secret-type file", out)
        self.assertEqual(self.fake.calls, [])

    def test_a_macos_bundles_symlinks_are_pushed_as_they_are(self):
        # a static host refuses a symlink; butler pushes it as a link, and a macOS .app holds them (Versions/Current)
        app = self.g.root / "build" / "mac" / "Game.app" / "Contents"
        (app / "Versions" / "A").mkdir(parents=True)
        (app / "Versions" / "A" / "game").write_bytes(b"fake mach-o")
        try:
            os.symlink("A", app / "Versions" / "Current", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("this machine cannot make a symlink (Windows without the privilege)")
        code, out = self.itch("--project", "someone/ship-test", "--site", self.g.root / "build" / "mac", "--channel",
                              "mac", "--userversion", "1.0.0", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("butler tags it mac", out)
        self.assertNotIn("symlink", out)

    def test_no_version_source_needs_userversion(self):
        (self.g.root / "project.godot").write_text('[application]\nconfig/name="Ship Test"\n', encoding="utf-8")
        code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site, "--dry-run")
        self.assertEqual(code, 2, out)
        self.assertIn("no version found in project.godot", out)
        code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site, "--userversion", "2.0.0",
                              "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("version: 2.0.0 (from --userversion)", out)

    def test_every_engines_version_source_is_read(self):
        sources = {"godot": 'config/version="1.0.1"\n', "web": '{\n  "name": "x",\n  "version": "1.0.1"\n}\n',
                   "bevy": '[package]\nname = "x"\nversion = "1.0.1"\nedition = "2021"\n',
                   "cpp-sdl2": "cmake_minimum_required(VERSION 3.21)\nproject(x VERSION 1.0.1 LANGUAGES CXX)\n",
                   "love2d": 'return {\n  name = "X",\n  version = "1.0.1",\n}\n',
                   "unity": "PlayerSettings:\n  productName: X\n  bundleVersion: 1.0.1\n",
                   "unreal": "[/Script/EngineSettings.GeneralProjectSettings]\nProjectVersion=1.0.1\n"}
        sources["web-3d"] = sources["rpgmaker-mz"] = sources["web"]
        for engine, text in sources.items():
            with self.subTest(engine=engine):
                rel = self.g.ship.VERSION_SOURCES[engine][0]
                meta = {"slug": "ship_test", "engine": engine}
                (self.g.root / ".game-kit.json").write_text(json.dumps(meta), encoding="utf-8")
                (self.g.root / rel).parent.mkdir(parents=True, exist_ok=True)
                (self.g.root / rel).write_text(text, encoding="utf-8")
                self.assertEqual(self.g.ship.game_version(), ("1.0.1", rel))

    def test_a_push_never_goes_ahead_unasked(self):
        with unittest.mock.patch.object(sys, "stdin", io.StringIO("")):
            code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site)
        self.assertEqual(code, 2, out)
        self.assertIn("pass --yes", out)
        self.assertEqual(self.fake.calls, [])

    def test_a_failed_push_and_status(self):
        code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site, "--yes",
                              fake=FakeButler(rc=1))
        self.assertEqual(code, 1, out)
        self.assertIn("butler push failed (exit 1)", out)
        code, out = self.itch("--project", "someone/ship-test", "--channel", "html5", "--status")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.calls, [["status", "someone/ship-test:html5"]])
        code, out = self.itch("--project", "someone/ship-test", "--status")
        self.assertEqual(code, 2, out)
        self.assertIn("--status needs --channel", out)

    def test_itch_never_needs_opentofu(self):
        with unittest.mock.patch.dict(os.environ, {"TOFU_BIN": ""}), \
                unittest.mock.patch.object(self.g.ship.shutil, "which", lambda name: None):
            code, out = self.itch("--project", "someone/ship-test", "--site", self.g.site, "--dry-run")
        self.assertEqual(code, 0, out)

    def test_the_real_subprocess_through_a_stand_in_butler(self):
        """A real butler process (a stand-in script) gets the push arguments, and the key only through its
        environment, never on its command line."""
        script = self.bin / "fake_butler.py"
        script.write_text(STAND_IN, encoding="utf-8")
        if os.name == "nt":
            wrapper = self.bin / "butler.cmd"
            wrapper.write_text(f'@"{sys.executable}" "%~dp0fake_butler.py" %*\r\n', encoding="utf-8")
        else:
            wrapper = self.bin / "butler-stand-in"
            wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$(dirname "$0")/fake_butler.py" "$@"\n',
                               encoding="utf-8")
            wrapper.chmod(0o755)
        log = self.g.root / "butler-calls.jsonl"
        with unittest.mock.patch.dict(os.environ, {"BUTLER_BIN": str(wrapper), "FAKE_BUTLER_LOG": str(log)}):
            out = io.StringIO()                             # a fresh module: ship.butler is the real one here
            spec = importlib.util.spec_from_file_location("ship_real_butler", self.g.root / "tools" / "cloud" /
                                                          "ship.py")
            ship = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(ship)
            ship.BUTLER_CREDS = (self.g.root / "no-creds",)
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = ship.main(["--target", "itch", "--project", "someone/ship-test", "--site", str(self.g.site),
                                  "--yes"])
            self.assertEqual(code, 0, out.getvalue())
            with unittest.mock.patch.dict(os.environ, {"FAKE_BUTLER_RC": "3"}):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    self.assertEqual(ship.main(["--target", "itch", "--project", "someone/ship-test", "--site",
                                                str(self.g.site), "--yes"]), 1)
        calls = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(calls[0]["argv"], ["push", str(self.g.site), "someone/ship-test:html5", "--userversion",
                                            "0.4.1"])
        self.assertTrue(calls[0]["key_set"])                # butler got the key through its environment
        self.assertNotIn(FAKE_KEY, log.read_text(encoding="utf-8"))
        self.assertNotIn(FAKE_KEY, out.getvalue())


# ---- #86: Steam with steamcmd (SteamPipe) ----------------------------------------------------
STEAM_STAND_IN = '''import json, os, sys
with open(os.environ["FAKE_STEAMCMD_LOG"], "a", encoding="utf-8") as f:
    vdf = sys.argv[sys.argv.index("+run_app_build") + 1] if "+run_app_build" in sys.argv else None
    f.write(json.dumps({"argv": sys.argv[1:], "stdin": sys.stdin.read() if sys.stdin else None,
                        "vdf": open(vdf, encoding="utf-8").read() if vdf else None}) + "\\n")
sys.exit(int(os.environ.get("FAKE_STEAMCMD_RC", "0")))
'''


class FakeSteamcmd:
    """Stands in for ship.steamcmd(): records each argument list and the VDF it was handed."""

    def __init__(self, rc=0):
        self.calls, self.vdfs, self.rc = [], [], rc

    def __call__(self, exe, args):
        self.calls.append(list(args))
        self.vdfs.append(Path(args[args.index("+run_app_build") + 1]).read_text(encoding="utf-8"))
        return self.rc


class SteamUpload(unittest.TestCase):
    """ship.py --target steam: the app build VDF, the steamcmd line, the dry run, the preview, the guardrails."""

    def setUp(self):
        self.g = Game()
        meta = {"slug": "ship_test", "game_name": "Ship Test", "engine": "godot"}
        (self.g.root / ".game-kit.json").write_text(json.dumps(meta), encoding="utf-8")
        (self.g.root / "project.godot").write_text('[application]\nconfig/version="0.4.1"\n', encoding="utf-8")
        self.bin = self.g.root / "bin"
        self.bin.mkdir()
        self.exe = self.bin / ("steamcmd.exe" if os.name == "nt" else "steamcmd")
        self.exe.write_text("not run: ship.steamcmd is patched\n", encoding="utf-8")
        self.win = self.g.root / "build" / "windows"
        self.win.mkdir(parents=True)
        (self.win / "game.exe").write_bytes(b"MZ\0\0fake")
        (self.win / "game.pdb").write_bytes(b"symbols")
        self.lin = self.g.root / "build" / "linux"
        self.lin.mkdir(parents=True)
        (self.lin / "game.x86_64").write_bytes(b"\x7fELFfake")
        self.fake = FakeSteamcmd()
        self.env = unittest.mock.patch.dict(os.environ, {"STEAMCMD_BIN": str(self.exe), "STEAM_USER": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.g.tmp.cleanup()

    def steam(self, *argv, fake=None):
        self.g.ship.steamcmd = fake or self.fake
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = self.g.ship.main(["--target", "steam", *map(str, argv)])
        return code, out.getvalue()

    def vdf(self):
        return (self.g.root / "deploy" / "steam" / "app_build_1234560.vdf").read_text(encoding="utf-8")

    def test_the_dry_run_prints_the_vdf_and_the_command_and_runs_nothing(self):
        code, out = self.steam("--app", 1234560, "--depot", 1234561, "--site", self.win, "--branch", "beta",
                               "--steam-user", "buildbot", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.calls, [])                       # nothing ran
        vdf = self.vdf()
        self.assertIn(vdf.rstrip("\n"), out)                        # the exact VDF is printed
        self.assertIn('"AppID" "1234560"', vdf)
        self.assertIn('"Desc" "ship-test 0.4.1 (beta)"', vdf)       # the slug and the engine's version
        self.assertIn('"SetLive" "beta"', vdf)
        self.assertIn('"1234561"', vdf)
        self.assertIn(f'"ContentRoot" "{os.path.join(str(self.win), "")}"', vdf)
        self.assertIn('"LocalPath" "*"', vdf)
        self.assertIn('"FileExclusion" "*.pdb"', vdf)               # debug symbols never ship
        self.assertNotIn('"Preview"', vdf)
        self.assertNotRegex(vdf.lower(), r"password|token")         # no login of any kind in the file
        vdf_path = self.g.root / "deploy" / "steam" / "app_build_1234560.vdf"
        self.assertIn("would run: " + self.g.ship.shown_command(
            [str(self.exe), "+login", "buildbot", "+run_app_build", str(vdf_path), "+quit"]), out)
        self.assertIn("nothing was run or uploaded", out)

    def test_a_dry_run_needs_no_account_but_an_upload_does(self):
        code, out = self.steam("--app", 1234560, "--depot", 1234561, "--site", self.win, "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("+login \"<build account>\"" if os.name == "nt" else "+login '<build account>'", out)
        self.assertIn("no build account named yet", out)
        code, out = self.steam("--app", 1234560, "--depot", 1234561, "--site", self.win, "--yes")
        self.assertEqual(code, 2, out)
        self.assertIn("no Steam build account", out)
        self.assertIn("Steam Guard", out)                            # says how to log in by hand
        self.assertEqual(self.fake.calls, [])
        with unittest.mock.patch.dict(os.environ, {"STEAM_USER": "buildbot"}):
            code, out = self.steam("--app", 1234560, "--depot", 1234561, "--site", self.win, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.calls[0][:2], ["+login", "buildbot"])
        self.assertEqual(self.fake.calls[0][2], "+run_app_build")
        self.assertEqual(self.fake.calls[0][-1], "+quit")
        self.assertNotIn('"SetLive"', self.fake.vdfs[0])             # no --branch: set live by hand
        self.assertIn("set the build live by hand", out)

    def test_two_depots_share_a_content_root(self):
        code, out = self.steam("--app", 1234560, "--depot", f"1234561={self.win}", "--depot", f"1234562={self.lin}",
                               "--steam-user", "buildbot", "--dry-run")
        self.assertEqual(code, 0, out)
        vdf = self.vdf()
        self.assertIn(f'"ContentRoot" "{os.path.join(str(self.g.root / "build"), "")}"', vdf)
        self.assertIn(f'"LocalPath" "{os.path.join("windows", "*")}"', vdf)
        self.assertIn(f'"LocalPath" "{os.path.join("linux", "*")}"', vdf)
        self.assertLess(vdf.index('"1234561"'), vdf.index('"1234562"'))   # in the order given

    def test_the_preview_never_sets_a_branch_live_and_is_confirmed_like_an_upload(self):
        # "Preview" "1" is not proven by a real run yet (verify): a preview asks like an upload and drops SetLive
        argv = ["--app", 1234560, "--depot", 1234561, "--site", self.win, "--branch", "beta", "--steam-user",
                "buildbot", "--preview"]
        with unittest.mock.patch.object(self.g.ship.sys, "stdin", None):   # no terminal, no --yes
            code, out = self.steam(*argv)
        self.assertEqual(code, 2, out)
        self.assertIn("pass --yes", out)
        self.assertEqual(self.fake.calls, [])
        code, out = self.steam(*argv, "--yes")
        self.assertEqual(code, 0, out)
        self.assertIn('"Preview" "1"', self.fake.vdfs[0])
        self.assertNotIn('"SetLive"', self.fake.vdfs[0])
        self.assertIn("nothing uploaded", out)

    def test_depots_on_two_drives_are_a_usage_error(self):
        with unittest.mock.patch.object(self.g.ship.os.path, "commonpath",
                                        unittest.mock.Mock(side_effect=ValueError("different drives"))):
            code, out = self.steam("--app", 1234560, "--depot", f"1={self.win}", "--depot", f"2={self.lin}",
                                   "--dry-run")
        self.assertEqual(code, 2, out)
        self.assertIn("different drives", out)
        self.assertNotIn("Traceback", out)

    def test_a_prompt_that_reads_end_of_file_asks_for_yes(self):
        # Windows reports the NUL device as a terminal, so input() can hit end-of-file: no traceback, exit 2
        tty = unittest.mock.Mock()
        tty.isatty.return_value = True
        with unittest.mock.patch.object(self.g.ship.sys, "stdin", tty), \
                unittest.mock.patch("builtins.input", unittest.mock.Mock(side_effect=EOFError)):
            code, out = self.steam("--app", 1234560, "--depot", 1, "--site", self.win, "--steam-user", "buildbot")
        self.assertEqual(code, 2, out)
        self.assertIn("pass --yes (nobody answered the prompt)", out)
        self.assertEqual(self.fake.calls, [])

    def test_an_upload_never_goes_ahead_unasked(self):
        with unittest.mock.patch.object(self.g.ship.sys, "stdin", None):
            code, out = self.steam("--app", 1234560, "--depot", 1234561, "--site", self.win, "--steam-user",
                                   "buildbot")
        self.assertEqual(code, 2, out)
        self.assertIn("pass --yes", out)
        self.assertEqual(self.fake.calls, [])

    def test_the_default_branch_is_never_set_live(self):
        for branch in ("default", "Default", "public"):
            with self.subTest(branch=branch):
                code, out = self.steam("--app", 1234560, "--depot", 1234561, "--site", self.win, "--branch", branch,
                                       "--dry-run")
                self.assertEqual(code, 2, out)
                self.assertIn("set live by hand", out)
        code, out = self.steam("--app", 1234560, "--depot", 1234561, "--site", self.win, "--branch", "Beta Two",
                               "--dry-run")
        self.assertEqual(code, 2, out)

    def test_steam_appid_txt_and_secrets_never_ship(self):
        (self.win / "Steam_AppID.txt").write_text("480\n", encoding="utf-8")
        code, out = self.steam("--app", 1234560, "--depot", 1234561, "--site", self.win, "--dry-run")
        self.assertEqual(code, 1, out)
        self.assertIn("Steam_AppID.txt must not ship", out)
        (self.win / "Steam_AppID.txt").unlink()
        (self.win / "keys.pem").write_text("x", encoding="utf-8")
        code, out = self.steam("--app", 1234560, "--depot", 1234561, "--site", self.win, "--dry-run")
        self.assertEqual(code, 1, out)
        self.assertIn("keys.pem: a secret-type file", out)
        self.assertEqual(self.fake.calls, [])

    def test_spacewar_is_for_api_tests_not_uploads(self):
        code, out = self.steam("--app", 480, "--depot", 481, "--site", self.win, "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("Spacewar", out)
        code, out = self.steam("--app", 480, "--depot", 481, "--site", self.win, "--steam-user", "buildbot", "--yes")
        self.assertEqual(code, 1, out)
        self.assertEqual(self.fake.calls, [])

    def test_bad_ids_folders_and_steps_are_usage_errors(self):
        cases = [
            ([], "needs --app"),
            (["--app", "12ab", "--depot", "1", "--site", self.win], "the app id is a number"),
            (["--app", "1234560"], "needs --depot"),
            (["--app", "1234560", "--depot", "x1", "--site", self.win], "the depot id is a number"),
            (["--app", "1234560", "--depot", "1234561"], "needs a build folder"),
            (["--app", "1234560", "--depot", "1", "--depot", "1", "--site", self.win], "given twice"),
            (["--app", "1234560", "--depot", "1", "--site", self.g.root / "nope"], "is no folder"),
            (["--app", "1234560", "--depot", "1", "--site", self.win, "--userversion", 'a"b'], "--userversion"),
            (["--app", "1234560", "--depot", "1", "--site", self.win, "--steam-user", "a b", "--yes"], "account name"),
            (["--app", "1234560", "--depot", "1", "--site", self.win, "--plan"], "--target steam takes"),
            (["--app", "1234560", "--depot", "1", "--site", self.win, "--status"], "--target steam takes"),
        ]
        for argv, msg in cases:
            with self.subTest(argv=argv):
                extra = [] if any(s in argv for s in ("--plan", "--status", "--yes")) else ["--dry-run"]
                code, out = self.steam(*argv, *extra)
                self.assertEqual(code, 2, out)
                self.assertIn(msg, out)
        empty = self.g.root / "build" / "empty"
        empty.mkdir()
        code, out = self.steam("--app", 1234560, "--depot", 1, "--site", empty, "--dry-run")
        self.assertEqual((code, "is empty" in out), (2, True), out)

    def test_a_quote_never_reaches_the_vdf(self):
        odd = self.g.root / 'build' / 'we"ird'
        if os.name == "nt":                                  # Windows folder names cannot hold a quote
            with self.assertRaises(self.g.ship.ToolError):
                self.g.ship.vdf_value("the content root", 'C:\\we"ird')
            return
        odd.mkdir()
        (odd / "game").write_bytes(b"x")
        code, out = self.steam("--app", 1234560, "--depot", 1, "--site", odd, "--dry-run")
        self.assertEqual(code, 2, out)
        self.assertIn("cannot go into a SteamPipe VDF", out)

    def test_steam_never_needs_opentofu_and_preview_is_steam_only(self):
        with unittest.mock.patch.dict(os.environ, {"TOFU_BIN": ""}), \
                unittest.mock.patch.object(self.g.ship.shutil, "which", lambda name: None):
            code, out = self.steam("--app", 1234560, "--depot", 1, "--site", self.win, "--dry-run")
        self.assertEqual(code, 0, out)
        code, out = self.g.run("--target", "aws", "--kind", "static", "--site", self.g.site, "--preview")
        self.assertEqual(code, 2, out)
        self.assertIn("--preview is for --target steam", out)

    def test_no_steamcmd_is_an_environment_problem_that_says_how_to_install_it(self):
        with unittest.mock.patch.dict(os.environ, {"STEAMCMD_BIN": ""}), \
                unittest.mock.patch.object(self.g.ship.shutil, "which", lambda name: None):
            code, out = self.steam("--app", 1234560, "--depot", 1, "--site", self.win, "--dry-run")
        self.assertEqual(code, 2, out)
        self.assertIn("steamcmd not found", out)
        self.assertIn("developer.valvesoftware.com/wiki/SteamCMD", out)

    def test_steamcmd_gets_a_closed_stdin_outside_a_terminal(self):
        """A login prompt with nobody to answer it must fail at once, not wait until the timeout (Windows reports
        the NUL device as a terminal, so the stand-in cannot tell: the call itself is checked)."""
        seen = []

        def run(cmd, **kw):
            seen.append(kw)
            return subprocess.CompletedProcess(cmd, 0)
        with unittest.mock.patch.object(self.g.ship.subprocess, "run", run):
            with unittest.mock.patch.object(self.g.ship.sys, "stdin", io.StringIO("")):
                self.g.ship.steamcmd(self.exe, ["+quit"])
            tty = unittest.mock.Mock()
            tty.isatty.return_value = True
            with unittest.mock.patch.object(self.g.ship.sys, "stdin", tty):
                self.g.ship.steamcmd(self.exe, ["+quit"])
        self.assertIs(seen[0]["stdin"], subprocess.DEVNULL)
        self.assertIsNone(seen[1]["stdin"])                             # a terminal: steamcmd may ask the user
        self.assertEqual(seen[0]["timeout"], self.g.ship.STEAMCMD_TIMEOUT_S)

    def test_a_failed_upload_is_a_failure(self):
        code, out = self.steam("--app", 1234560, "--depot", 1, "--site", self.win, "--steam-user", "buildbot",
                               "--yes", fake=FakeSteamcmd(rc=5))
        self.assertEqual(code, 1, out)
        self.assertIn("steamcmd failed (exit 5)", out)

    def test_the_real_subprocess_through_a_stand_in_steamcmd(self):
        """A real steamcmd process (a stand-in script) gets the login name and the VDF, never a password, and has
        its stdin closed outside a terminal, so a login prompt cannot wait forever."""
        script = self.bin / "fake_steamcmd.py"
        script.write_text(STEAM_STAND_IN, encoding="utf-8")
        if os.name == "nt":
            wrapper = self.bin / "steamcmd.cmd"
            wrapper.write_text(f'@"{sys.executable}" "%~dp0fake_steamcmd.py" %*\r\n', encoding="utf-8")
        else:
            wrapper = self.bin / "steamcmd-stand-in"
            wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$(dirname "$0")/fake_steamcmd.py" "$@"\n',
                               encoding="utf-8")
            wrapper.chmod(0o755)
        log = self.g.root / "steamcmd-calls.jsonl"
        spec = importlib.util.spec_from_file_location("ship_real_steamcmd", self.g.root / "tools" / "cloud" /
                                                      "ship.py")
        ship = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ship)
        out = io.StringIO()
        with unittest.mock.patch.dict(os.environ, {"STEAMCMD_BIN": str(wrapper), "FAKE_STEAMCMD_LOG": str(log)}), \
                unittest.mock.patch.object(ship.sys, "stdin", io.StringIO("")):   # not a terminal
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = ship.main(["--target", "steam", "--app", "1234560", "--depot", "1234561", "--site",
                                  str(self.win), "--branch", "beta", "--steam-user", "buildbot", "--yes"])
            self.assertEqual(code, 0, out.getvalue())
            with unittest.mock.patch.dict(os.environ, {"FAKE_STEAMCMD_RC": "6"}):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    self.assertEqual(ship.main(["--target", "steam", "--app", "1234560", "--depot", "1234561",
                                                "--site", str(self.win), "--steam-user", "buildbot", "--yes"]), 1)
        calls = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()]
        vdf_path = self.g.root / "deploy" / "steam" / "app_build_1234560.vdf"
        self.assertEqual(calls[0]["argv"], ["+login", "buildbot", "+run_app_build", str(vdf_path), "+quit"])
        self.assertEqual(calls[0]["stdin"], "")                          # closed: EOF at once, no waiting
        self.assertIn('"SetLive" "beta"', calls[0]["vdf"])
        self.assertIn("steamcmd failed (exit 6)", out.getvalue())


@unittest.skipUnless(TOFU, "OpenTofu is not installed (TOFU_BIN or tofu on PATH)")
class RealOpenTofu(unittest.TestCase):
    """The real OpenTofu, offline apart from fetching the providers once: nothing here needs an account."""

    def test_modules_are_formatted(self):
        r = subprocess.run([TOFU, "fmt", "-check", "-recursive", "-no-color", str(HERE / "modules")],
                           capture_output=True, encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(r.returncode, 0, "unformatted (tofu fmt -recursive tools/cloud/modules):\n" + r.stdout)

    def test_every_generated_deployment_validates(self):
        g = Game()
        try:
            for target in TARGETS:
                for kind, opts in (("static", ["--site", g.site]),
                                   ("container", ["--image", "ghcr.io/me/server:1.0", "--port", 8080,
                                                  "--domain", "game.example.com"])):
                    with self.subTest(target=target, kind=kind):
                        out = io.StringIO()
                        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                            code = g.ship.main(["--target", target, "--kind", kind, "--check", "--tofu", TOFU,
                                                *map(str, opts), *ALL_OPTS])
                        self.assertEqual(code, 0, out.getvalue())
                        self.assertIn("the deployment is valid", out.getvalue())
        finally:
            g.tmp.cleanup()


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    unittest.main(verbosity=1)
