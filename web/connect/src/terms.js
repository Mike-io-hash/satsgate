// Terms acceptance on the connect page. The core decides who may charge; this only shows the
// question when the account has not accepted the current version, and sends the answer with verify.

export const TERMS_URL = 'https://satsgate.org/terms'

export const TERMS_COPY = {
  acceptBefore: 'I accept the ',
  link: 'Satsgate terms',
  acceptAfter:
    '. I am not in Cuba, Iran, North Korea, or the Crimea, Donetsk, or Luhansk regions of Ukraine, I am not on a sanctions list, I am not collecting for anyone who is, and I will not get around the region block with a VPN, a proxy, or Tor.',
  newAccount: 'This account cannot charge buyers until you accept the terms.',
  paused: 'Charging is paused until you accept the terms. It turns back on as soon as you do.',
  accepted: (version) => `Terms accepted (version ${version}).`,
}

export function graceLine(day) {
  return `Accept the terms by the end of ${day} UTC to keep charging.`
}

// What the confirm screen needs: null when the server does not ask, or the account already accepted.
export function termsView(info) {
  if (!info || typeof info.terms_version !== 'string' || !info.terms_version) return null
  if (info.terms_accepted === true) return null
  let line = TERMS_COPY.newAccount
  if (typeof info.terms_grace_until === 'string' && info.terms_grace_until) {
    line = info.terms_can_charge === true ? graceLine(info.terms_grace_until) : TERMS_COPY.paused
  }
  const url = typeof info.terms_url === 'string' && info.terms_url.startsWith('https://') ? info.terms_url : TERMS_URL
  return { version: info.terms_version, url, line }
}

// Continue is enabled only when every box the screen shows is checked.
export function canContinue({ walletChecked, termsChecked, view, busy }) {
  if (busy || !walletChecked) return false
  return view ? termsChecked === true : true
}

export function verifyBody(address, signature, acceptVersion) {
  const body = { address, signature }
  if (typeof acceptVersion === 'string' && acceptVersion) body.accept_terms = acceptVersion
  return body
}

export function acceptedLine(result, sentVersion) {
  if (!sentVersion || !result || result.terms_accepted !== true) return null
  return TERMS_COPY.accepted(result.terms_version || sentVersion)
}
