"""Terminal QR for a BOLT11 invoice, drawn with block characters a phone camera can scan."""

from __future__ import annotations

import io

import segno


def invoice_blocks(invoice: str) -> str | None:
    """Half-block QR (two modules per character row). None when the invoice is empty or too long."""
    if not invoice or len(invoice) > 4096:
        return None
    # A BOLT11 invoice is case-insensitive. Uppercase with low correction is a smaller QR.
    if invoice[:2].lower() == "ln":
        code = segno.make(invoice.upper(), error="l")
    else:
        code = segno.make(invoice, error="m")
    out = io.StringIO()
    code.terminal(out=out, compact=True, border=2)
    return out.getvalue()
