"""Source-data checks for usage teaching; no live meter or native client calls."""

import ast
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent


def test_usage_documentation_names_the_shared_claude_memo():
    source = (SCRIPTS / "oc_usage.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    module_doc = ast.get_docstring(tree)
    assert "60 s disk memo per exact token" in module_doc
    assert "including failures" in module_doc
    assert "injected fetches bypass" in module_doc
    assert "zero local caches" not in module_doc
    assert "zero flocks" not in module_doc
    for name in ("claude_usage", "account_usage", "claude_accounts_usage"):
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
        assert "60 s memo" in ast.get_docstring(function)
        prefix = "\n".join(source.splitlines()[function.lineno - 8:function.lineno - 1])
        assert "60 s memo" in prefix
        assert "zero caches" not in prefix
        assert "zero detached renewals, caches" not in prefix


def test_usage_help_names_the_shared_claude_read_boundary():
    source = (SCRIPTS / "oc_usage.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    epilog = next(
        keyword.value.value
        for node in ast.walk(main) if isinstance(node, ast.Call)
        for keyword in node.keywords
        if keyword.arg == "epilog" and isinstance(keyword.value, ast.Constant)
    )
    assert "60 s memo" in epilog
    assert "zero local caches" not in epilog
    assert "--provider grok --renew" in epilog
    assert "60 s memo" in ast.get_docstring(main)
    prefix = "\n".join(source.splitlines()[main.lineno - 8:main.lineno - 1])
    assert "60 s memo" in prefix
    assert "zero caches" not in prefix


def test_usage_account_help_names_the_explicit_provider_override():
    tree = ast.parse((SCRIPTS / "oc_usage.py").read_text(encoding="utf-8"))
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    help_text = next(
        keyword.value.value
        for node in ast.walk(main)
        if isinstance(node, ast.Call)
        and any(isinstance(arg, ast.Constant) and arg.value == "--account" for arg in node.args)
        for keyword in node.keywords if keyword.arg == "help"
    )
    assert "without --provider" in help_text
    assert "P:LABEL" in help_text
    assert "--provider P --account LABEL" in help_text


def test_manager_guide_names_raw_usage_rows_not_a_subscription_envelope():
    guide = (ROOT / "docs/claude-headless-manager.md").read_text(encoding="utf-8")
    section = guide.split("Check any enrolled account's room", 1)[1].split(
        "Claude quota reads", 1
    )[0]
    assert "`claude_accounts` rows" in section
    for field in ("observed_at", "chatgpt", "chatgpt_accounts", "neon_accounts", "providers"):
        assert f"`{field}`" in section
    assert "`label`, `selected`, `status` and `reading`" in section
    assert "`subscriptions.accounts`" not in section
    assert "adds the normalized" not in section
    assert "subscriptions snapshot [--provider P] [--all]" in section
