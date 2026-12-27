import assert from 'node:assert/strict'
import { readdir, readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { describe, test } from 'node:test'
import { fileURLToPath } from 'node:url'

import { formatAddressBlocks } from '../src/address.js'
import { confirmView, emailConfirmFailure, renderEmailPage } from '../src/confirm-email.js'
import { COPY, ERROR_MESSAGES, GENERIC_ERROR, emailSaveFailed, expirySentence, messageForError } from '../src/copy.js'
import { continuePlan, emailMode, saveEmailThenContinue } from '../src/email-step.js'
import { isUserRejection, phoneSignHint } from '../src/errors.js'
import { utf8ToHex } from '../src/hex.js'
import { isProjectId } from '../src/project.js'
import { isEmailConfirmPath, readConnectToken, readEmailToken, takeConnectToken, takeEmailToken } from '../src/token.js'

// EIP-55 address from keccak("satsgate-test-payee")[-20:].
const SAMPLE = '0x862E9Fd82d2AC9D3938051C29e65Eb9C71923010'

describe('connect token', () => {
  test('reads t from the fragment and rejects anything else', () => {
    assert.equal(readConnectToken('#t=sgc_abcDEF-123_zzzzzzzz'), 'sgc_abcDEF-123_zzzzzzzz')
    assert.equal(readConnectToken('#t=sgc_short'), null)
    assert.equal(readConnectToken('#x=sgc_abcDEF-123_zzzzzzzz'), null)
    assert.equal(readConnectToken(''), null)
    assert.equal(readConnectToken('#t=sg_account-key-value-xx'), null)
  })

  test('replaceState drops the hash and keeps the token only as a return value', () => {
    const location = {
      pathname: '/connect/',
      search: '',
      hash: '#t=sgc_abcDEF-123_zzzzzzzz',
    }
    const history = {
      url: '',
      replaceState(_state, _title, url) {
        this.url = url
      },
    }
    const token = takeConnectToken(location, history)
    assert.equal(token, 'sgc_abcDEF-123_zzzzzzzz')
    assert.equal(history.url, '/connect/')
    assert.equal(history.url.includes('#'), false)
    assert.equal(history.url.includes('sgc_'), false)
  })

  test('reads an sge_ token from the fragment and strips it', () => {
    assert.equal(readEmailToken('#t=sge_abcDEF-123_zzzzzzzz'), 'sge_abcDEF-123_zzzzzzzz')
    assert.equal(readEmailToken('#t=sgc_abcDEF-123_zzzzzzzz'), null)
    assert.equal(readEmailToken('#t=sge_short'), null)
    const location = {
      pathname: '/connect/confirm-email',
      search: '',
      hash: '#t=sge_abcDEF-123_zzzzzzzz',
    }
    const history = {
      url: '',
      replaceState(_state, _title, url) {
        this.url = url
      },
    }
    const token = takeEmailToken(location, history)
    assert.equal(token, 'sge_abcDEF-123_zzzzzzzz')
    assert.equal(history.url, '/connect/confirm-email')
    assert.equal(history.url.includes('sge_'), false)
    assert.equal(isEmailConfirmPath('/connect/confirm-email'), true)
    assert.equal(isEmailConfirmPath('/connect/confirm-email/'), true)
    assert.equal(isEmailConfirmPath('/connect/'), false)
  })
})

describe('error copy', () => {
  test('every connect error has plain words and an unknown code is generic', () => {
    const expected = {
      stale_challenge: 'The signing window expired. Tap Continue to get a new message.',
      bad_signature: 'The signature does not match this address. Make sure you sign with the same wallet and account you connected.',
      smart_wallet_not_supported:
        'Smart-contract wallets are turned off on this server. Use a regular wallet address you control.',
      smart_wallet_not_on_base: 'This smart wallet is not on Base. Deploy it on Base, or use another wallet.',
      smart_wallet_check_unavailable:
        'We could not reach Base to check this wallet. Nothing changed. Try again in a minute.',
      alert_email_already_set: 'Change it with python -m satsgate email you@example.com (if python is not found, use python3 on macOS and Linux, or py on Windows).',
      email_unavailable:
        'Alert email is not available on this server. You can add it later with python -m satsgate email you@example.com (if python is not found, use python3 on macOS and Linux, or py on Windows).',
      connect_link_invalid:
        'This link is missing, expired, or already used. Ask for a new one with POST /v1/client/payee/evm/connect using your account key or a machine key.',
      rate_limited: 'Too many attempts. Wait a minute and try again.',
      unreachable: 'Satsgate could not be reached. Try again in a minute.',
      cancelled: 'Cancelled. Nothing changed.',
    }
    for (const [code, text] of Object.entries(expected)) {
      assert.equal(messageForError(code), text)
      assert.equal(ERROR_MESSAGES[code], text)
    }
    assert.equal(messageForError('no_such_code'), GENERIC_ERROR)
    assert.equal(messageForError(''), GENERIC_ERROR)
    assert.equal(/anonymous/i.test(JSON.stringify(ERROR_MESSAGES)), false)
  })
})

describe('expiry sentence', () => {
  const stay = 'Keep this tab open. Refreshing forgets the link.'

  test('does not add a second period when the locale already ends with one', () => {
    const cases = [
      '29/10/2026, 6:41:17 p.m.',
      '29/10/2026, 6:41:17 a.m.',
      '29/10/2026, 6:41:17 p. m.',
      '29/10/2026 18:41:17。',
    ]
    for (const when of cases) {
      const line = expirySentence(when)
      assert.equal(line, `This link expires ${when} ${stay}`)
      assert.equal(line.includes('..'), false, line)
    }
  })

  test('keeps a single period when the locale does not end with one', () => {
    const cases = [
      '10/29/2026, 6:41:17 PM',
      '29/10/2026, 18:41:17',
      '29.10.2026, 18:41:17',
    ]
    for (const when of cases) {
      const line = expirySentence(when)
      assert.equal(line, `This link expires ${when}. ${stay}`)
      assert.equal(line.includes('..'), false, line)
    }
  })

  test('no sampled locale formats into a double period', () => {
    const sample = new Date('2026-10-29T18:41:17Z')
    const locales = ['en-US', 'en-GB', 'en-IE', 'en-AU', 'en-CA', 'es-AR', 'es-MX', 'es-ES', 'pt-BR', 'fr-FR', 'de-DE', 'ja-JP', 'ar', 'zh-CN']
    for (const locale of locales) {
      const line = expirySentence(sample.toLocaleString(locale))
      assert.equal(line.includes('..'), false, `${locale}: ${line}`)
      assert.match(line, /^This link expires .+ Keep this tab open\. Refreshing forgets the link\.$/)
    }
  })
})

describe('callout copy', () => {
  test('adds the two titles and the lock without rewriting the exchange body', () => {
    assert.equal(COPY.baseTitle, '✅ USDC on Base only')
    assert.equal(COPY.baseMiddle, 'Buyers pay USDC on the Base network (')
    assert.equal(COPY.exchangeTitle, '⚠️ Do not use an exchange deposit address')
    assert.equal(
      COPY.exchangeBefore,
      'Use an address from a wallet you control, such as MetaMask, Rabby, Coinbase Wallet, Trust Wallet, Rainbow or a hardware wallet. ',
    )
    assert.equal(COPY.exchangeStrong, 'Do not use a deposit address from an exchange')
    assert.equal(
      COPY.exchangeAfter,
      ' (Coinbase.com, Binance, Kraken, OKX and others). Exchanges can change or retire deposit addresses, may not credit USDC sent this way, and you could lose the payments.',
    )
    assert.equal(
      COPY.neverAsk,
      '🔒 Satsgate will never ask for your seed phrase (recovery phrase) or private key. If any page or person does, it is a scam.',
    )
    assert.equal(COPY.verified, 'Verified ✓')
  })
})

describe('personal_sign encoding', () => {
  test('encodes UTF-8 including newlines', () => {
    assert.equal(utf8ToHex('a\nb'), '0x610a62')
    assert.equal(utf8ToHex('Satsgate x402 payee\n'), '0x536174736761746520783430322070617965650a')
  })
})

describe('address read-back', () => {
  test('keeps checksum case and groups the hex in blocks of four', () => {
    assert.equal(formatAddressBlocks(SAMPLE), '0x 862E 9Fd8 2d2A C9D3 9380 51C2 9e65 Eb9C 7192 3010')
    assert.throws(() => formatAddressBlocks(SAMPLE.toLowerCase().slice(0, 10)))
  })
})

describe('project id', () => {
  test('accepts 32 hex characters and rejects anything else', () => {
    assert.equal(isProjectId('a'.repeat(32)), true)
    assert.equal(isProjectId('A'.repeat(32)), true)
    assert.equal(isProjectId(''), false)
    assert.equal(isProjectId('g'.repeat(32)), false)
    assert.equal(isProjectId('ab'), false)
    assert.equal(isProjectId(null), false)
  })
})

describe('sign hints', () => {
  test('asks a laptop user to check the phone only for WalletConnect', () => {
    assert.equal(phoneSignHint('Mozilla/5.0 (X11; Linux x86_64)', 'WALLET_CONNECT'), 'Check your phone: your wallet is asking you to sign.')
    assert.equal(phoneSignHint('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile', 'WALLET_CONNECT'), '')
    assert.equal(phoneSignHint('Mozilla/5.0 (X11; Linux x86_64)', 'INJECTED'), '')
  })

  test('treats a rejected signature as a cancel', () => {
    assert.equal(isUserRejection({ code: 4001 }), true)
    assert.equal(isUserRejection({ code: 'ACTION_REJECTED' }), true)
    assert.equal(isUserRejection({ message: 'User rejected the request' }), true)
    assert.equal(isUserRejection({ message: 'network down' }), false)
  })
})

describe('page source', () => {
  test('does not name a transaction, typed-data, or permission method', async () => {
    const dir = fileURLToPath(new URL('../src/', import.meta.url))
    const names = await walk(dir)
    const forbidden = [
      'eth_sendTransaction',
      'eth_signTypedData',
      'eth_signTypedData_v4',
      'wallet_requestPermissions',
      'localStorage',
      'sessionStorage',
    ]
    for (const name of names) {
      const text = await readFile(name, 'utf8')
      for (const method of forbidden) {
        assert.equal(text.includes(method), false, `${name} contains ${method}`)
      }
      assert.equal(/anonymous/i.test(text), false, `${name} says anonymous`)
    }
    assert.ok(names.length > 0)
  })

  test('styles the approved card without an inline style', async () => {
    const css = await readFile(fileURLToPath(new URL('../src/style.css', import.meta.url)), 'utf8')
    const main = await readFile(fileURLToPath(new URL('../src/main.js', import.meta.url)), 'utf8')
    const tokens = ['#e9eef0', '#f7931a', '#d6f3e4', '#12a36a', '#0b6b46', '#ffe1cc', '#e8590c', '#b23f00', '#e3e7e8']
    for (const token of tokens) assert.equal(css.includes(token), true, token)
    assert.equal(main.includes('expirySentence'), true)
    assert.equal(main.includes('${COPY.stay}'), false)
    assert.equal(main.includes('style='), false)
    assert.equal(main.includes("coinbasePreference: 'all'"), true)
    const boot = main.slice(main.indexOf('async function boot'))
    assert.equal(boot.includes('isEmailConfirmPath'), true)
    assert.equal(boot.indexOf('isEmailConfirmPath') < boot.indexOf('loadSession'), true)
    assert.equal(boot.includes('setupModal'), false)
    assert.equal(boot.includes('createAppKit'), false)
  })
})

describe('alert email step', () => {
  test('shows the field only when alerts are available and none is confirmed', () => {
    assert.equal(emailMode(null), 'hidden')
    assert.equal(emailMode({ email_alerts_available: false, alert_email_status: 'none' }), 'hidden')
    assert.equal(emailMode({ email_alerts_available: true, alert_email_status: 'none' }), 'none')
    assert.equal(emailMode({ email_alerts_available: true, alert_email_status: 'pending' }), 'pending')
    assert.equal(emailMode({ email_alerts_available: true, alert_email_status: 'confirmed' }), 'confirmed')
  })

  test('the empty-field reminder shows once, then Continue proceeds', async () => {
    const main = await readFile(fileURLToPath(new URL('../src/main.js', import.meta.url)), 'utf8')
    const copy = await readFile(fileURLToPath(new URL('../src/copy.js', import.meta.url)), 'utf8')
    assert.equal(main.includes('Continue without'), false)
    assert.equal(copy.includes('Continue without'), false)
    assert.equal(copy.includes("addEmail: 'Add email'"), true)
    assert.equal(main.includes('COPY.addEmail'), true)
    assert.equal(continuePlan({ mode: 'none', draft: '', reminded: false }), 'remind')
    assert.equal(continuePlan({ mode: 'none', draft: '  ', reminded: true }), 'sign')
    assert.equal(continuePlan({ mode: 'none', draft: 'a@b.co', reminded: false }), 'save-and-sign')
    assert.equal(continuePlan({ mode: 'pending', draft: '', reminded: false }), 'sign')
    assert.equal(continuePlan({ mode: 'confirmed', draft: 'a@b.co', reminded: false }), 'sign')
    assert.equal(continuePlan({ mode: 'hidden', draft: '', reminded: false }), 'sign')
  })

  test('a failed email save still continues to signing', async () => {
    let signed = false
    const note = await saveEmailThenContinue({
      post: async () => {
        throw new Error('no')
      },
      sign: async () => {
        signed = true
      },
      draft: 'a@b.co',
    })
    assert.equal(signed, true)
    assert.equal(note, 'no')
    assert.equal(
      emailSaveFailed('That does not look like an email address.'),
      "We couldn't save the email: That does not look like an email address. You can add it later with python -m satsgate email you@example.com (if python is not found, use python3 on macOS and Linux, or py on Windows).",
    )
  })
})

function emailDom() {
  const document = {
    title: '',
    createElement(tag) {
      return {
        tag,
        className: '',
        type: '',
        textContent: '',
        children: [],
        listeners: {},
        setAttribute() {},
        addEventListener(name, fn) { this.listeners[name] = fn },
        append(...nodes) { this.children.push(...nodes) },
      }
    },
  }
  const root = { children: [], replaceChildren(...nodes) { this.children = nodes } }
  return { document, root }
}

function textOf(node) {
  const parts = []
  const walk = (item) => {
    if (!item || typeof item !== 'object') return
    if (item.textContent) parts.push(item.textContent)
    for (const child of item.children || []) walk(child)
  }
  walk(node)
  return parts.join('\n')
}

describe('email confirmation screen', () => {
  test('each state has its own screen and does not confirm until the button is pressed', async () => {
    const clicks = []
    const pending = confirmView({ pending: 's***@passmail.com', clientId: 26 })
    assert.equal(pending.heading, 'Confirm your alert email')
    assert.equal(pending.body, 'Confirm s***@passmail.com for security alerts on Satsgate account #26.')
    assert.equal(pending.button, 'Confirm email')
    assert.match(pending.note, /Nothing changes until you confirm/)
    assert.match(pending.never, /seed phrase/)

    const { document, root } = emailDom()
    renderEmailPage(document, root, pending, () => clicks.push('confirm'))
    assert.equal(document.title, 'Confirm alert email — Satsgate')
    assert.equal(clicks.length, 0)
    const page = textOf(root)
    assert.match(page, /Confirm email/)
    assert.equal(page.includes('USDC'), false)
    assert.equal(page.includes('exchange'), false)
    assert.equal(page.includes('non-custodial'), false)
    assert.equal(page.includes('wallet'), false)
    const button = root.children[0].children.find((node) => node.tag === 'button')
    assert.equal(button.className, 'primary confirm-email')
    button.listeners.click()
    assert.deepEqual(clicks, ['confirm'])

    const loading = confirmView({ loading: true })
    assert.equal(loading.body, 'Checking this link…')
    assert.equal(loading.button, null)

    const invalid = confirmView({ invalid: true })
    assert.equal(invalid.button, null)
    assert.equal(invalid.body, 'This link is missing, expired, or already used.')
    assert.match(invalid.next, /python -m satsgate email you@example.com/)

    const done = confirmView({ done: true, clientId: 26 })
    assert.match(done.body, /✓ Email confirmed\. Security alerts are on for Satsgate account #26\./)
    assert.equal(done.next, 'You can close this page.')

    const previewRetry = emailConfirmFailure({ code: 'unreachable' }, { loading: true })
    assert.equal(confirmView(previewRetry).body, 'We could not confirm right now. Try again in a minute.')
    assert.equal(confirmView(previewRetry).button, null)
    const confirmRetry = emailConfirmFailure({ code: 'rate_limited' }, { pending: 's***@passmail.com', clientId: 26 })
    assert.equal(confirmView(confirmRetry).button, 'Confirm email')
    assert.equal(emailConfirmFailure({ code: 'email_link_invalid' }, { pending: 's***@passmail.com' }).invalid, true)

    const main = await readFile(fileURLToPath(new URL('../src/main.js', import.meta.url)), 'utf8')
    const shell = main.slice(main.indexOf('function shell'), main.indexOf('function renderInvalid'))
    assert.match(shell, /COPY\.title/)
    assert.match(shell, /baseNote\(\)/)
    assert.match(shell, /exchangeNote\(\)/)
    assert.match(shell, /footer\(\)/)
    assert.equal(main.includes('function renderEmailConfirm() {\n  renderEmailPage('), true)
    assert.equal(COPY.title, 'Connect the wallet that will receive USDC on Base')
    assert.match(COPY.footer, /non-custodial/)
  })
})

async function walk(dir) {
  const entries = await readdir(dir, { withFileTypes: true })
  const files = []
  for (const entry of entries) {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) files.push(...(await walk(path)))
    else files.push(path)
  }
  return files
}
