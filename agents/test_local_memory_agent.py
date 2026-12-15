"""The local pre-pass keeps a fact only when its quote is really in the transcript (no model is called)."""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_spec = importlib.util.spec_from_file_location("local_memory_agent", HERE / "local_memory_agent.py")
lma = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lma)

TEXT = "USER: please use uv, not pip, for every\nPython project here.\nASSISTANT: ok"


def fact(**over):
    return {"content": "The user wants uv instead of pip for Python projects.", "kind": "preference",
            "domain": "python", "confidence": 0.9, "quote": "use uv, not pip", **over}


def test_a_real_quote_passes_and_is_not_stored():
    facts, dropped = lma.clean_facts([fact()], TEXT)
    assert [f["content"] for f in facts] == [fact()["content"]] and dropped == 0
    assert "quote" not in facts[0]


def test_whitespace_and_case_do_not_matter():
    assert lma.clean_facts([fact(quote="USE UV,  NOT PIP, for every python project")], TEXT)[1] == 0


def test_an_invented_quote_is_dropped_and_counted():
    assert lma.clean_facts([fact(quote="always run the linter before committing")], TEXT) == ([], 1)


def test_missing_short_or_odd_quotes_are_dropped():
    bad = [{k: v for k, v in fact().items() if k != "quote"}, fact(quote="use uv"), fact(quote=None), fact(quote=7)]
    assert lma.clean_facts(bad, TEXT) == ([], 4)


def test_the_prompt_asks_for_a_quote():
    assert '"quote"' in lma.PROMPT
