"""MCP tools. Wallet URIs and API keys are read from the environment, never from arguments."""

from __future__ import annotations

from mcp.server.mcpserver import Image, MCPServer
from mcp.types import ToolAnnotations

from satsgate_mcp import __version__
from satsgate_mcp.buyer import Buyer, BuyerError, Presentation
from satsgate_mcp.config import ConfigError, Settings, load_settings
from satsgate_mcp.store import Store
from satsgate_mcp.urls import UrlError

_INSTRUCTIONS = (
    "Satsgate buyer tools. discover and quote read a 402 and do not pay. "
    "A 402 may offer Lightning, USDC via x402, or both. "
    "pay_and_fetch with mode human returns a BOLT11 invoice and a QR when Lightning is offered; "
    "then call check_payment with the payment_hash until the content arrives. No preimage is required. "
    "mode nwc pays Lightning from the wallet configured in the server environment, never from a tool argument. "
    "This server does not hold an EVM key and does not sign x402. When the USDC amount is inside the USD cap, "
    "the tool returns the payment requirements. Call pay_and_fetch again with payment_signature set to a "
    "PAYMENT-SIGNATURE from an external wallet. If the origin fails, retry that same payment_signature. "
    "Do not send it together with an L402 Authorization. "
    "A used-up Lightning token is quoted again and is not paid inside the same call unless auto-pay is enabled "
    "and the invoice is inside the configured sats budget. "
    "On the hosted gate, content comes from the seller after a signed receipt. Satsgate does not serve it. "
    "remote_list_tools and remote_call_tool call tools on a remote MCP server. Listing and the handshake are never paid. After paying a remote tool's invoice, call remote_call_tool again with the same url and tool, not check_payment. "
    "Do not ask the user to paste a wallet connection string, an API key, or a private key into the chat."
)

_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
_PAY = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)


def _error(exc: Exception) -> dict:
    if isinstance(exc, BuyerError):
        return {"ok": False, "error": exc.code, "detail": exc.message}
    if isinstance(exc, UrlError):
        return {"ok": False, "error": "invalid_url", "detail": str(exc)}
    if isinstance(exc, ConfigError):
        return {"ok": False, "error": "config", "detail": str(exc)}
    return {"ok": False, "error": "internal", "detail": "The tool failed before a payment was made."}


def _present(result: Presentation) -> list:
    if result.qr_png:
        return [result.payload, Image(data=result.qr_png, format="png")]
    return [result.payload]


def build_server(buyer: Buyer | None = None, settings: Settings | None = None) -> MCPServer:
    if buyer is None:
        loaded = settings or load_settings()
        buyer = Buyer(loaded, store=Store(loaded.data_dir))
    mcp = MCPServer(
        "satsgate",
        instructions=_INSTRUCTIONS,
        version=__version__,
    )

    @mcp.tool(annotations=_READ, structured_output=False)
    async def discover(url: str, method: str = "GET") -> dict:
        """Request a URL with no payment and read a 402.

        Lightning fields are the price in sats, max_uses, access_seconds, and invoice expiry.
        An x402 offer adds network, asset, atomic amount, human USDC, payTo, resource, scheme,
        and expiry. Both are returned when the 402 offers both. Does not pay and does not sign.
        """
        try:
            return await buyer.discover(url, method)
        except (BuyerError, UrlError, ConfigError) as exc:
            return _error(exc)

    @mcp.tool(annotations=_READ, structured_output=False)
    async def quote(url: str, method: str = "GET") -> dict:
        """Same lookup as discover, with a short summary a person can read. Does not pay."""
        try:
            return await buyer.quote(url, method)
        except (BuyerError, UrlError, ConfigError) as exc:
            return _error(exc)

    @mcp.tool(annotations=_PAY, structured_output=False)
    async def pay_and_fetch(
        url: str,
        mode: str = "human",
        method: str = "GET",
        body: str | None = None,
        payment_signature: str | None = None,
        preimage: str | None = None,
    ) -> list:
        """Fetch a paywalled URL.

        mode human returns the Lightning invoice, a text QR, and a PNG when that rail is offered.
        Then call check_payment. If the seller's Lightning Address advertises LUD-21 verify, pay from
        any Lightning wallet and do not send a preimage. If it does not, pass preimage (64 hex).
        mode nwc pays Lightning with the NWC URI from the environment,
        inside the sats budget. A token that still has uses or time left is reused and is not paid again.
        x402 is not signed here. Within the USD cap the result tells an external wallet what to pay.
        Pass that wallet's PAYMENT-SIGNATURE as payment_signature to retry. The same value can be
        sent again if the origin failed. Do not pass an L402 header or a preimage in the same call.
        A fresh 402 token_used_up is returned as a new quote unless SATSGATE_MCP_AUTO_PAY is on
        and the new invoice is inside the sats budget.
        """
        try:
            return _present(await buyer.pay_and_fetch(url, mode, method, body, payment_signature, preimage))
        except (BuyerError, UrlError, ConfigError) as exc:
            return [_error(exc)]

    @mcp.tool(annotations=_READ, structured_output=False)
    async def remote_list_tools(url: str) -> list:
        """List the tools of a remote MCP server at url. Free: it never calls a tool and never pays."""
        try:
            return _present(await buyer.remote_list_tools(url))
        except (BuyerError, UrlError, ConfigError) as exc:
            return [_error(exc)]

    @mcp.tool(annotations=_PAY, structured_output=False)
    async def remote_call_tool(
        url: str,
        tool: str,
        arguments: dict | None = None,
        mode: str = "human",
        payment_signature: str | None = None,
        preimage: str | None = None,
    ) -> list:
        """Call one tool on a remote MCP server at url with arguments. If the tool is priced, mode human returns a Lightning invoice and a QR. If the seller's Lightning Address advertises LUD-21 verify, pay from any Lightning wallet and call remote_call_tool again with the same url and tool. If it does not, pass preimage (64 hex). mode nwc pays from the environment wallet inside the caps. payment_signature sends an x402 PAYMENT-SIGNATURE from an external wallet. A stored token is reused for later calls to the same tool."""
        try:
            return _present(await buyer.remote_call_tool(url, tool, arguments, mode, payment_signature, preimage))
        except (BuyerError, UrlError, ConfigError) as exc:
            return [_error(exc)]

    @mcp.tool(annotations=_READ, structured_output=False)
    async def check_payment(payment_hash: str, preimage: str | None = None) -> list:
        """Poll a human payment and, once it has settled, fetch the URL.

        One call does one poll. payment_pending means call again after retry_after_seconds.
        When a restricted key and resource are known, this first calls the core
        no-preimage status route with consume=false, then retries the URL with the macaroon.
        Without a key, the URL itself is the poll: the proxy asks core.
        If the seller's Lightning Address advertises LUD-21 verify, do not send a preimage.
        If it does not, pass preimage (64 hex) and the retry sends Authorization: L402 <macaroon>:<preimage>.
        """
        try:
            return _present(await buyer.check_payment(payment_hash, preimage))
        except (BuyerError, UrlError, ConfigError) as exc:
            return [_error(exc)]

    @mcp.tool(annotations=_READ, structured_output=False)
    async def credits_balance() -> dict:
        """Read GET /v1/balance. An sgr_ key can read balance_msat, quota, and the estimate.

        This tool does not top up, change the payee, rotate a key, or create an account.
        """
        try:
            return await buyer.credits_balance()
        except (BuyerError, UrlError, ConfigError) as exc:
            return _error(exc)

    @mcp.tool(annotations=_READ, structured_output=False)
    async def challenge_status(payment_hash: str, expected_resource: str | None = None) -> dict:
        """Read GET /v1/paywall/status with consume=false. Does not take a use and does not pay.

        The macaroon is the one stored by discover or pay_and_fetch. It is not a tool argument.
        """
        try:
            return await buyer.challenge_status(payment_hash, expected_resource)
        except (BuyerError, UrlError, ConfigError) as exc:
            return _error(exc)

    @mcp.tool(annotations=_READ, structured_output=False)
    async def list_sites() -> dict:
        """List approved, listed sites from the public directory.

        The default is GET /v1/sites on SATSGATE_MCP_CORE_URL. Each row has a name,
        slug, gate URL, and routes (price in sats and, when present, USD).
        SATSGATE_MCP_REGISTRY, when set, replaces that with a JSON file or another URL.
        """
        try:
            return await buyer.list_sites()
        except (BuyerError, UrlError, ConfigError) as exc:
            return _error(exc)

    return mcp
