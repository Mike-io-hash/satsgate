# Flow diagrams

Four animated diagrams show how Satsgate works. Each one has the same flow written as text below it, for readers who cannot see the animation and for agents.

The files are plain SVG: no scripts and no outside requests. They follow the light or dark theme of the page, and show every step at once when the reader prefers reduced motion.

## How a paid request works

![Animated diagram: a buyer requests a paid URL and gets a 402 with the price. The buyer pays the seller's wallet directly, in Lightning or USDC on Base, and retries with proof of payment. The request is then served. After the free quota, a fee comes from the seller's prepaid balance. No KYC and non-custodial.](global.svg)

```mermaid
sequenceDiagram
    participant B as Buyer
    participant P as Seller's paywall (Satsgate)
    participant W as Seller's wallet
    participant A as Seller's API
    B->>P: 1. Buyer requests a paid URL
    P-->>B: 2. Seller's paywall answers 402 with a price
    B->>W: 3. Buyer pays the seller's wallet directly
    B->>P: 4. Buyer retries with proof of payment
    P->>A: Forward request
    A-->>P: Response
    P-->>B: 5. Payment confirmed, request served
    Note over W: 6. No KYC and non-custodial
    Note over P: 7. Fee comes from prepaid balance
```

Hosted gate: the buyer pays at the gate, gets a receipt, and shows it to the seller's server.
Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. Requests paid in USDC: at least US$0.001, until batch settlement exists.

## satsgate-proxy

![Animated diagram of satsgate-proxy: requests reach the proxy first. A priced route without payment gets a 402. The buyer pays the seller's wallet directly and retries with proof of payment. The proxy forwards the request with a signature header for your origin. When the origin answers 2xx, the unlock fee is debited from the seller's prepaid balance, and only then. If the origin fails, the fee is not debited.](proxy.svg)

```mermaid
sequenceDiagram
    participant B as Buyer
    participant P as Satsgate proxy
    participant W as Seller's wallet
    participant A as Seller's API
    participant L as Satsgate balance
    B->>P: 1. Requests reach the proxy first
    P-->>B: 2. Priced route, no payment: 402
    B->>W: 3. Buyer pays the seller's wallet
    B->>P: 4. Retry with proof of payment
    P->>A: 5. Proxy forwards, signed for your origin
    alt Origin answers 2xx
        A-->>P: 6. Origin answers 2xx
        P-->>B: Paid response
        P->>L: 7. Fee debited only after 2xx
    else Origin fails
        A-->>P: Origin error
        P-->>B: Error passed through
        Note over P,L: 8. Origin error: fee not debited
    end
```

Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. Requests paid in USDC: at least US$0.001, until batch settlement exists.

## satsgate-mcp, the buyer side

![Animated diagram of satsgate-mcp on the buyer side: add satsgate-mcp to your agent client and set spending caps first. The discover tool reads the 402 price without paying. Then either a connected wallet pays the seller's wallet directly, or a person scans the invoice. The tool retries with proof of payment and the response comes back to the agent. A valid token is reused, so the same access is not paid twice.](mcp.svg)

```mermaid
sequenceDiagram
    participant A as Agent
    participant M as satsgate-mcp
    participant S as Seller's paywall (Satsgate)
    participant W as Seller's wallet
    A->>M: 1. Add satsgate-mcp to your agent client
    Note over M: 2. Set spending caps first
    M->>S: 3. discover reads the 402 price
    S-->>M: 402 with price
    M->>W: 4. Pay: wallet, or a person scans
    M->>S: 5. Retry with proof of payment
    S-->>M: Paid response
    M-->>A: 6. Response comes back to the agent
    M->>S: Next call, stored token
    Note over M,S: 7. Valid token reused, not paid twice
```

## satsgate init

![Animated diagram of satsgate init in proxy mode, as a person runs it. Optionally, before init, you can pay a demo paywall yourself: one real 10-sat payment to your own address. You run uvx satsgate init, choose how to charge, add your Lightning Address, and init opens a free account saved in ~/.satsgate/. You confirm the prices in one table, init checks that an unpaid request gets a 402 and nothing is paid, writes the config with secrets in .env, and you start the proxy behind your public URL.](cli.svg)

```mermaid
sequenceDiagram
    participant Y as You
    participant I as satsgate init
    participant API as Satsgate API
    participant F as Your project folder
    opt Optional: pay a demo paywall yourself
        Y->>I: satsgate try (real 10-sat payment to your own address)
    end
    Y->>I: 1. Run uvx satsgate init
    I->>Y: 2. Choose how to charge
    Y->>I: 3. Add your Lightning Address
    I->>API: 4. Free account, saved in ~/.satsgate/
    API-->>I: Account key
    I->>Y: 5. Confirm prices, one table
    I->>API: 6. Test 402 check: nothing is paid
    API-->>I: 402 with price
    I->>F: 7. Config written, secrets in .env
    Y->>Y: 8. Start the proxy behind your public URL
```
