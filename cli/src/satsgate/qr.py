"""Terminal QR for a BOLT11 invoice, drawn with block characters a phone camera can scan."""

from __future__ import annotations

import io

import segno


def invoice_blocks(invoice: str) -> str | None:
    """Half-block QR (two modules per character row). None when the invoice is empty or too long."""
    if not invoice or len(invoice) > 4096:
        return None
    code = segno.make(invoice, error="m")
    out = io.StringIO()
    code.terminal(out=out, compact=True, border=2)
    return out.getvalue()
