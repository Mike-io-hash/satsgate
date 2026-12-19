# Satsgate hosted gate: terms of use

Effective date: 2026-12-18.

These terms cover the hosted gate at `https://gate.satsgate.org` and the prepaid balance a vendor holds with Satsgate. They are the agreement for that service as of the effective date above. If you do not accept a new version, stop using the service, unless that version says that an earlier version you accepted still applies.

They also apply when you use the Satsgate API, `satsgate init`, the self-hosted proxy, `protect`, `@paid_tool`, or the connect page at `https://satsgate.org/connect` with the Satsgate service.

## Accepting these terms

A vendor accepts these terms by an affirmative act: ticking the terms box on the connect page, answering yes in `satsgate init` or `satsgate try`, passing `--accept-terms` to `satsgate init`, `satsgate try`, or `satsgate status`, or sending the current version in `accept_terms` to the API. Satsgate records the version accepted and the time of acceptance. Creating an account, connecting a wallet, or continuing to use the service does not by itself record acceptance.

A vendor who opens an account on or after the effective date cannot charge buyers, in live or test mode, until they accept these terms.

A vendor who already had an account before the effective date may keep charging buyers through the end of a grace date that is at least 14 days after the effective date. The exact grace date is shown in `satsgate init`, `satsgate status`, and on the connect page. After that date, Satsgate pauses charging for that account until the vendor accepts these terms. Acceptance turns charging back on at once.

When a new version takes effect, Satsgate asks vendors to accept it the next time they use `satsgate init`, `satsgate status`, or the connect page. A vendor who does not accept a new version must stop using the service, unless the new version says that an earlier version they accepted still applies.

## What Satsgate is

Satsgate is a 402 gateway. A buyer can pay in Lightning or in USDC on Base, using the x402 protocol. The payment goes to the vendor's own wallet. Satsgate does not take custody of buyer funds, does not split a payment, and does not take a fee from the buyer's payment.

A buyer who is an agent can pay a Lightning invoice to any Lightning Address. A person paying with a QR code needs a payee Lightning Address that advertises LUD-21 verify. If it does not, the vendor can offer USDC on Base, or the person can paste the payment preimage.

## Vendor content

The vendor is solely responsible for the content, services, payout addresses, and conduct of any site, project, or route they connect to Satsgate. Satsgate does not review, host, or deliver that content. After payment, the buyer redeems a receipt at the vendor's own origin.

A route may be an HTTP API or a tool on a remote MCP server. A successful paid call to such a tool is a live unlock. It uses the same prepaid balance and the same monthly free quota.

## Accounts and projects

A vendor may open an account without paying and without giving personal data. Email is optional and is used only for security alerts and balance alerts the vendor asked for.

An account may contain one or more projects, each with its own project API key and optional payout addresses. Projects are part of the account, and the account holder is responsible for all of its projects and for safeguarding both the account API key and every project API key. All projects under an account share that account's prepaid balance and monthly free quota.

Test mode is free. It does not debit the prepaid balance and it does not use the monthly free quota.

The `satsgate init` command opens that free account or reuses an existing account, can create a project and a test route, and can run a free test payment. It does not debit the prepaid balance.

## Live unlocks

Each account has 500 free successful live unlocks per UTC calendar month, shared across all of its projects. Unused free unlocks do not carry over. They reset at 00:00:00 UTC on day 1. Accounts that settle to the same verified EVM address or the same Lightning Address share one monthly quota.

After the free quota, Satsgate charges 2 sats per successful live unlock, capped at 10% of the item. On USDC, until batch settlement exists, the charge is also at least US$0.001. No date is promised for batch settlement. Lightning does not use that floor.

## Prepaid balance

The prepaid balance is a closed-loop credit counted in millisatoshis. It is not money. It is not redeemable for sats, USDC, or fiat. It does not expire. The monthly free quota does expire, as described above.

A top-up has a minimum (1,000 sats on Lightning, US$1 on USDC). A bonus may apply to a single top-up. It is not stacked and it is not based on lifetime volume. Referral credit is separate from the bonus; see Referral program. If the BTC accounting rate is missing or older than one hour, a USDC top-up is rejected. Lightning top-ups are not.

## Referral program

Each account has a referral code. An account created on or after 2026-12-10 can add one referral code before its first paid top-up and within 180 days of being created.

When a referred account makes its first paid top-up (Lightning, or USDC on Base mainnet) within 180 days of being created, Satsgate adds referral credit: the referred account gets credit equal to that top-up, up to 10,000 sats, and the referring account gets the same amount. A referring account receives its part once it has at least one paid live unlock and an accepted payout address, within 180 days of that top-up.

Referral credit is prepaid balance issued by Satsgate. It is not a payment from one account to another. Like the rest of the prepaid balance, it is not money, it is not redeemable for sats, USDC, or fiat, it cannot be transferred, and it does not expire. It is added on top of any top-up bonus and is not a second bonus. Referral credit is not a top-up.

An account can have one referrer and can be rewarded once as a referred account. A referring account can receive up to 20 rewards in any 365 days. Satsgate may limit the total referral credit added in a calendar month; rewards above that limit stay pending and are added later, in order. The referred account must settle to a payout address that no other account uses. No one may refer themselves or an account they control.

To take part, an account must have accepted the version of these terms that includes this section. An account that accepted version 2026-12-05 may keep using the service under that version without taking part in the program.

Satsgate may remove unused referral credit if the program is abused, if referral codes are spread by spam, or if an account is suspended for abuse or sanctions. Satsgate may change or end the program by updating these terms; credit already added stays.

## Refunds

A refund, when one is given, is a credit to the prepaid balance only. Satsgate does not send sats or USDC back. An automatic credit repairs a debit that should not have happened. A manual credit is for Satsgate's own error, claimed within about 30 days by writing to the contact below, and reviewed by an operator. There is no refund because the vendor's origin failed after a receipt was issued. Satsgate is not a party to a dispute between a buyer and a vendor.

## Access, sanctions, and receipts

Satsgate does not provide its service to vendors or buyers located in, resident in, or ordinarily based in Cuba, Iran, North Korea, or the Crimea, Donetsk, or Luhansk regions of Ukraine (together, the **blocked countries and regions**), or to anyone on a sanctions list maintained by the United States, the United Nations, the European Union, or the United Kingdom. When the country list is configured, Satsgate refuses requests from IP addresses in Cuba, Iran, or North Korea, and from Tor exit nodes. An IP address check cannot reliably detect the Crimea, Donetsk, or Luhansk regions, so those regions are covered by these terms and by the vendor declaration below.

**Vendor declaration.** By accepting these terms, a vendor declares that: (a) the vendor is not located in, resident in, or ordinarily based in a blocked country or region; (b) the vendor is not on a sanctions list maintained by the United States, the United Nations, the European Union, or the United Kingdom, and is not owned or controlled by anyone who is; and (c) the vendor does not use Satsgate on behalf of, or to collect payments for, anyone described in (a) or (b). The vendor must tell Satsgate promptly if any of this stops being true.

**No circumvention.** No one may use a VPN, a proxy, Tor, or any other tool to hide or misrepresent their location in order to get around the region block, or help anyone else do so.

EVM payout addresses are checked against a sanctions list. A receipt lasts up to 24 hours. After it expires, or after its uses are spent, the buyer needs a new payment.

Satsgate has no duty to monitor vendor content or activity. It may disable a site, project, or account used for illegal or sanctioned activity.

These checks are reasonable efforts. They are not a guarantee that every request from a blocked country or region is detected. Nothing in this section limits the vendor's own responsibility to comply with sanctions laws that apply to the vendor.

## Contact

To report abuse, or to claim a manual credit, write to `satsgateapp@proton.me`. That is the same address published on the API manifest and on the public site directory.

## Privacy

Buyers do not get Satsgate accounts. Satsgate does not collect buyer personal data at signup. An IP address may be used to rate-limit signups and quotes. What is stored for a buyer limit is a hash, not a profile. Logs do not contain API keys, webhook secrets, or preimages.

## Changes

A new version is identified by its effective date. If you do not accept it, stop using the service, unless the new version says that an earlier version you accepted still applies.

The versions of 2026-11-27 and 2026-12-10 remain available at `https://satsgate.org/terms/2026-11-27` and `https://satsgate.org/terms/2026-12-10`.
