export const DOCS_URL = 'https://github.com/Mike-io-hash/satsgate#hosted-gate-x402'

export const SEPOLIA_USDC_URL = 'https://sepolia.basescan.org/token/0x036CbD53842c5426634e7929541eC2318f3dCF7e'
export const BASE_USDC_URL = 'https://basescan.org/token/0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913'

export const COPY = {
  title: 'Connect the wallet that will receive USDC on Base',
  baseTitle: '✅ USDC on Base only',
  baseMiddle: 'Buyers pay USDC on the Base network (',
  baseSepolia: 'Base Sepolia',
  baseBetween: ' while a site is in test mode, ',
  baseLive: 'Base',
  baseAfter: ' when the site is live). USDC sent on Ethereum, Polygon, Solana, Arbitrum or any other network is not accepted.',
  exchangeTitle: '⚠️ Do not use an exchange deposit address',
  exchangeBefore: 'Use an address from a wallet you control, such as MetaMask, Rabby, Coinbase Wallet, Trust Wallet, Rainbow or a hardware wallet. ',
  exchangeStrong: 'Do not use a deposit address from an exchange',
  exchangeAfter: ' (Coinbase.com, Binance, Kraken, OKX and others). Exchanges can change or retire deposit addresses, may not credit USDC sent this way, and you could lose the payments.',
  neverAsk: '🔒 Satsgate will never ask for your seed phrase (recovery phrase) or private key. If any page or person does, it is a scam.',
  footer: 'Satsgate is non-custodial: buyers pay this address directly and Satsgate never holds your funds. No KYC.',
  currentBefore: 'Your current address is ',
  currentAfter: '. Connecting a different address replaces it and turns USDC off on your sites until you turn it on again. Connecting the same address again changes nothing.',
  currentWithCardAfter: '. Connecting a different address replaces it. Connecting the same address again leaves it as it is.',
  different: 'different',
  usdcCardTitle: 'USDC on your sites',
  usdcHelp: 'Your signature covers this, once.',
  back: 'Back',
  checkbox: 'This is a wallet I control on Base. It is not an exchange deposit address.',
  question: 'Is this the address where you want to receive USDC on Base?',
  signing: 'Signing is free. It does not send a transaction or move funds.',
  connect: 'Connect wallet',
  continue: 'Continue',
  sign: 'Sign',
  copy: 'Copy',
  copied: 'Copied',
  stay: 'Keep this tab open. Refreshing forgets the link.',
  unconfigured: 'Wallet connection is not configured yet.',
  verified: 'Verified ✓',
  savedTitle: 'Address saved',
  blockedBefore: 'Paid service is paused for this account: its payout address is blocked. Buyers cannot pay your sites, and credit top-ups are paused. Your credit balance is kept. Next step: contact Satsgate support (see SUPPORT.md in the repository).',
  railsCleared: 'USDC was turned off on your sites because the address changed. Turn it back on with PATCH /v1/sites/{slug}.',
  closePage: 'You can close this page. This link no longer works.',
  mismatch: 'The verified address does not match the wallet you connected.',
  docs: 'How to create a connect link',
  loading: 'Checking this link…',
  tryAgain: 'Try again',
  otherWallet: 'Use a different wallet',
  safe: "Using a Safe? In the Safe app on Base, open WalletConnect and paste the link from 'Copy link'. If your Safe needs more than one signer, the other owners must sign in the Safe app before the window ends.",
  checking: 'Checking the signature on Base…',
  contractWallet: 'This is a smart-contract wallet on Base. USDC on other networks sent to this address may not be recoverable.',
  emailLabel: 'Email for security alerts (recommended)',
  emailHelp: 'We email you about security events on your account, such as payout address changes or a low balance. No marketing. Optional.',
  emailSaved: 'Check your inbox to confirm. Alerts start after you confirm.',
  emailRemind: 'Without an alert email, nobody will tell you if your payout address changes or your balance runs low.',
  addEmail: 'Add email',
  emailDifferent: 'Use a different email',
  confirmedEmail:
    "✓ Email confirmed. You'll get an email about low or zero balance, payout address changes, account key rotation, alert email changes, referral rewards and webhook problems.",
  emailLinkInvalid: 'This link is missing, expired, or already used.',
  emailLinkNext: 'To get a new one, run: python -m satsgate email you@example.com (if python is not found, use python3 on macOS and Linux, or py on Windows)',
  emailConfirmHeading: 'Confirm your alert email',
  emailConfirmButton: 'Confirm email',
  emailConfirmNote: 'If you did not ask for this, close this page. Nothing changes until you confirm.',
  emailConfirmRetry: 'We could not confirm right now. Try again in a minute.',
  emailConfirmTitle: 'Confirm alert email — Satsgate',
}

export function emailSaveFailed(reason) {
  const text = String(reason || '').replace(/[.。]+$/u, '')
  return `We couldn't save the email: ${text}. You can add it later with python -m satsgate email you@example.com (if python is not found, use python3 on macOS and Linux, or py on Windows).`
}

export function confirmEmailSentence(masked, clientId) {
  return `Confirm ${masked} for security alerts on Satsgate account #${clientId}.`
}

export const ERROR_MESSAGES = {
  stale_challenge: 'The signing window expired. Tap Continue to get a new message.',
  terms_version_mismatch: 'The terms changed while this page was open. Ask for a new connect link and accept the current version.',
  bad_signature: 'The signature does not match this address. Make sure you sign with the same wallet and account you connected.',
  smart_wallet_not_supported: 'Smart-contract wallets are turned off on this server. Use a regular wallet address you control.',
  smart_wallet_not_on_base: 'This smart wallet is not on Base. Deploy it on Base, or use another wallet.',
  smart_wallet_check_unavailable: 'We could not reach Base to check this wallet. Nothing changed. Try again in a minute.',
  alert_email_already_set: 'Change it with python -m satsgate email you@example.com (if python is not found, use python3 on macOS and Linux, or py on Windows).',
  email_unavailable: 'Alert email is not available on this server. You can add it later with python -m satsgate email you@example.com (if python is not found, use python3 on macOS and Linux, or py on Windows).',
  invalid_email: 'That does not look like an email address.',
  connect_link_invalid: 'This link is missing, expired, or already used. Ask for a new one with POST /v1/client/payee/evm/connect using your account key or a machine key.',
  payee_not_allowed: 'This address cannot be used with Satsgate. Use a different wallet address. If you think this is a mistake, write to Satsgate support (see SUPPORT.md in the repository).',
  paid_service_paused: COPY.blockedBefore,
  region_unavailable: "Requests from this region or from Tor aren't accepted. Nothing changed. See https://satsgate.org/terms",
  rate_limited: 'Too many attempts. Wait a minute and try again.',
  unreachable: 'Satsgate could not be reached. Try again in a minute.',
  cancelled: 'Cancelled. Nothing changed.',
}

export const GENERIC_ERROR = 'Something went wrong. Nothing was changed. Try again.'

export function messageForError(code) {
  if (Object.prototype.hasOwnProperty.call(ERROR_MESSAGES, code)) return ERROR_MESSAGES[code]
  return GENERIC_ERROR
}

// A locale time such as "6:41:17 p.m." already ends with a period. The
// sentence adds one only when the formatted value does not.
const ALREADY_CLOSES = /[.。．]$/

export function expirySentence(when) {
  const text = String(when ?? '').trim()
  if (!text) return `This link expires . ${COPY.stay}`
  const gap = ALREADY_CLOSES.test(text) ? ' ' : '. '
  return `This link expires ${text}${gap}${COPY.stay}`
}
