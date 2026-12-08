import ast
import re
from pathlib import Path

import pytest

from backend.market.fake import FakeProvider
from backend.market.groww import GrowwProvider
from backend.market.groww_client import PricesOnlyClient, PricesOnlyFeed
from backend.market.provider import MarketDataProvider

FORBIDDEN = re.compile(r"order|place|cancel|modify|trade|position|portfolio|holding|margin|fund|basket|gtt", re.I)


@pytest.mark.parametrize("cls", [MarketDataProvider, FakeProvider, GrowwProvider])
def test_provider_exposes_prices_only(cls):
    public = {n for n in dir(cls) if not n.startswith("_")}
    assert public == {"get_ltp", "get_quote", "get_intraday_candles"}
    assert not [n for n in public if FORBIDDEN.search(n)]


SDK_STEM = re.compile(r"\b\w*(order|position|holding|margin|portfolio|gtt|oco|smart|profile|fund|ledger)\w*\s*\(", re.I)
SDK_CALLS_ALLOWED = {"get_ltp", "get_quote", "get_historical_candles",
                     "get_instrument_by_exchange_and_trading_symbol", "get_access_token",
                     "subscribe_ltp", "unsubscribe_ltp"}

ROOT = Path(__file__).resolve().parents[2]
GROWW_CLIENT = ROOT / "backend/market/groww_client.py"
WRAPPERS = {"PricesOnlyClient", "PricesOnlyFeed"}
SDK_SLOTS = {"__api", "__feed", "_PricesOnlyClient__api", "_PricesOnlyFeed__feed"}
SDK_CLASSES = {"GrowwAPI", "GrowwFeed"}
CONSTANT = re.compile(r"^[A-Z][A-Z0-9_]*$")


def test_market_files_call_no_order_or_portfolio_method():
    files = sorted((ROOT / "backend/market").glob("*.py"))
    assert GROWW_CLIENT in files and len(files) > 3
    for p in files:
        assert not SDK_STEM.search(p.read_text()), p


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def test_groww_client_calls_only_allowlisted_sdk_methods():
    """Every use of the stored SDK objects (self.__api, self.__feed) and of GrowwAPI/GrowwFeed is either
    a call of an allowlisted method, the constructor, a constant read, the slot assignment, or handing
    self.__api to GrowwFeed(...). Nothing else (no aliasing, no other attribute) is allowed."""
    tree = ast.parse(GROWW_CLIENT.read_text())
    parent = _parents(tree)
    called: set[str] = set()
    slot_uses = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute) or not isinstance(node.value, ast.Name):
            continue
        up = parent.get(node)
        if node.value.id == "self" and node.attr in SDK_SLOTS:
            slot_uses += 1
            if isinstance(node.ctx, ast.Store):
                continue
            if (isinstance(up, ast.Call) and node in up.args and isinstance(up.func, ast.Name)
                    and up.func.id == "GrowwFeed"):
                continue
            assert isinstance(up, ast.Attribute), f"SDK object used bare at line {node.lineno}"
            call = parent.get(up)
            if isinstance(call, ast.Call) and call.func is up and up.attr in SDK_CALLS_ALLOWED:
                called.add(up.attr)
                continue
            _check_close_use(node, parent)
        elif node.value.id in SDK_CLASSES:
            if isinstance(up, ast.Call) and up.func is node:
                called.add(node.attr)
            elif (node.value.id, node.attr) == ("GrowwFeed", "_nats_clients"):
                _check_close_use(node, parent)
            else:
                assert CONSTANT.match(node.attr), f"{node.value.id}.{node.attr} at line {node.lineno}"
    assert slot_uses > 0 and called, "the AST walk found nothing; the test is not looking at the right code"
    _check_constructed_objects(tree, parent)
    assert called <= SDK_CALLS_ALLOWED, called - SDK_CALLS_ALLOWED


# PricesOnlyFeed.close() tears the SDK feed down (growwapi 1.5.0 internals). Each use of self.__feed there must sit
# in exactly one of these whole calls, compared as source text, so each internal is tied to the call that consumes
# it and nothing else can be wrapped around or passed in. Nowhere else may self.__feed be used other than by
# calling an allowlisted method.
CLOSE_FEED_CALLS = {
    "GrowwFeed._nats_clients.pop(self.__feed._client_key, None)",
    "asyncio.run_coroutine_threadsafe(self.__feed._nats_client._socket.close(), self.__feed._nats_client._loop)",
    "self.__feed._nats_client._loop.call_soon_threadsafe(self.__feed._nats_client._loop.stop)",
    "self.__feed._nats_client.consume_thread.join(FEED_CLOSE_TIMEOUT)",
    "self.__feed._nats_client.consume_thread.is_alive()",
    "self.__feed._nats_client._loop.close()",
}


def _in_feed_close(node: ast.AST, parent: dict) -> bool:
    funcs = [a for a in _ancestors(node, parent) if isinstance(a, (ast.FunctionDef, ast.AsyncFunctionDef))]
    classes = [a for a in _ancestors(node, parent) if isinstance(a, ast.ClassDef)]
    return bool(funcs) and funcs[0].name == "close" and bool(classes) and classes[0].name == "PricesOnlyFeed"


def _outermost_call(node: ast.AST, parent: dict) -> ast.Call | None:
    """The outermost call around node within its statement."""
    found = None
    for a in _ancestors(node, parent):
        if isinstance(a, ast.stmt):
            break
        if isinstance(a, ast.Call):
            found = a
    return found


def _check_close_use(node: ast.Attribute, parent: dict) -> None:
    """node is self.__feed (or GrowwFeed._nats_clients) used other than as a plain allowlisted method call."""
    call = _outermost_call(node, parent)
    text = ast.unparse(call) if call is not None else None
    assert text in CLOSE_FEED_CALLS and _in_feed_close(node, parent), \
        f"SDK feed internal used at line {node.lineno}: {text}"


def _is_sdk_constructor(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in SDK_CLASSES


def _is_wrapper_arg(node: ast.AST, up: ast.AST | None) -> bool:
    return (isinstance(up, ast.Call) and node in up.args and isinstance(up.func, ast.Name)
            and up.func.id in WRAPPERS)


def _check_constructed_objects(tree: ast.AST, parent: dict) -> None:
    """A GrowwAPI(...)/GrowwFeed(...) result may only go straight into PricesOnlyClient(...)/PricesOnlyFeed(...),
    either directly or through a local name used for nothing else. So no method is ever called on it here."""
    for node in ast.walk(tree):
        if not _is_sdk_constructor(node):
            continue
        up = parent.get(node)
        if _is_wrapper_arg(node, up):
            continue
        assert (isinstance(up, ast.Assign) and len(up.targets) == 1 and isinstance(up.targets[0], ast.Name)), \
            f"SDK object built and used other than by a wrapper, line {node.lineno}"
        name = up.targets[0].id
        func = next(f for f in _ancestors(up, parent) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)))
        uses = [n for n in ast.walk(func) if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load)]
        assert uses, f"{name} built but unused, line {node.lineno}"
        for n in uses:
            assert _is_wrapper_arg(n, parent.get(n)), f"local SDK object {name} used at line {n.lineno}"


def _ancestors(node: ast.AST, parent: dict):
    while node in parent:
        node = parent[node]
        yield node


def test_ast_check_catches_an_alias_of_a_constructed_sdk_object():
    bad = ast.parse("def f(t):\n    api = GrowwAPI(t)\n    api.place_x()\n    return PricesOnlyClient(api)\n")
    with pytest.raises(AssertionError):
        _check_constructed_objects(bad, _parents(bad))
    ok = ast.parse("def f(t):\n    api = GrowwAPI(t)\n    return PricesOnlyClient(api)\n")
    _check_constructed_objects(ok, _parents(ok))


def test_close_allowlist_rejects_other_feed_internals():
    def check(body: str, cls: str = "PricesOnlyFeed", fn: str = "close"):
        tree = ast.parse(f"class {cls}:\n    def {fn}(self):\n" + "".join(f"        {ln}\n" for ln in body.splitlines()))
        par = _parents(tree)
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.attr in ("__feed", "_nats_clients"):
                _check_close_use(n, par)

    for ok in CLOSE_FEED_CALLS:
        check(ok)
        check(f"done = {ok}")
    for bad in (
        "log.warning(self.__feed._client_key)",                                    # would log the JWT and seed
        "asyncio.run_coroutine_threadsafe(evil(), self.__feed._nats_client._loop)",
        "x = self.__feed._nats_client",
        "self.__feed.groww_api.place_x()",
        "self.__feed._nats_client._socket.publish()",
        "self.__feed._nats_client._loop.call_soon_threadsafe(evil)",
        "self.__feed._nats_client._loop.call_soon_threadsafe(self.__feed._nats_client._loop.stop, 1)",
        "GrowwFeed._nats_clients.pop(self.__feed._client_key, None).x()",
        "f(GrowwFeed._nats_clients.pop(self.__feed._client_key, None))",
        "GrowwFeed._nats_clients.clear()",
        "self.__feed._nats_client.consume_thread.join(99)",
    ):
        with pytest.raises(AssertionError):
            check(bad)
    with pytest.raises(AssertionError):
        check("GrowwFeed._nats_clients.pop(self.__feed._client_key, None)", fn="other")
    with pytest.raises(AssertionError):
        check("GrowwFeed._nats_clients.pop(self.__feed._client_key, None)", cls="Other")


def test_sdk_creds_cleanup_only_in_groww_client():
    """Only groww_client.py touches the SDK's credential files, and make_feed deletes them in a finally."""
    for p in sorted((ROOT / "backend").rglob("*.py")):
        if p == GROWW_CLIENT:
            continue
        assert not re.search(r"\.creds\b|_sdk_files|growwapi\.common", p.read_text()), p
    tree = ast.parse(GROWW_CLIENT.read_text())
    make = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "make_feed")
    finals = [s for t in ast.walk(make) if isinstance(t, ast.Try) for s in t.finalbody]
    assert any(isinstance(s, ast.Expr) and isinstance(s.value, ast.Call)
               and getattr(s.value.func, "id", None) == "_remove_sdk_creds" for s in finals)


def test_sdk_reachable_only_through_groww_client():
    files = sorted((ROOT / "backend").rglob("*.py"))
    assert GROWW_CLIENT in files and len(files) > 10
    for p in files:
        if p == GROWW_CLIENT:
            continue
        text = p.read_text()
        assert not re.search(r"^\s*(import|from)\s+growwapi", text, re.M), p
        assert not re.search(r"\bGroww(API|Feed)\b|_PricesOnly(Client|Feed)__", text), p


@pytest.mark.parametrize("cls,allowed", [
    (PricesOnlyClient, {"login", "ltp", "quote", "candles", "exchange_token", "make_feed"}),
    (PricesOnlyFeed, {"subscribe_ltp", "get_ltp", "unsubscribe_ltp", "close"})])
def test_wrappers_expose_allowlist_only(cls, allowed):
    assert {n for n in dir(cls) if not n.startswith("_")} == allowed
    assert not hasattr(cls, "__getattr__")
