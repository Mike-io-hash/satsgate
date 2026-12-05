import assert from 'node:assert/strict'
import { describe, test } from 'node:test'

import { postVerify } from '../src/api.js'
import { ERROR_MESSAGES } from '../src/copy.js'
import { TERMS_COPY, TERMS_URL, acceptedLine, canContinue, graceLine, termsView, verifyBody } from '../src/terms.js'

describe('terms on the connect page', () => {
  test('nothing shows when the server does not ask or the account already accepted', () => {
    assert.equal(termsView(null), null)
    assert.equal(termsView({ terms_version: null }), null)
    assert.equal(termsView({ terms_version: '2026-12-05', terms_accepted: true }), null)
  })

  test('a new account, an account in grace, and a paused account each get one line', () => {
    const base = { terms_version: '2026-12-05', terms_accepted: false, terms_url: 'https://satsgate.org/terms' }
    assert.deepEqual(termsView({ ...base, terms_can_charge: false, terms_grace_until: null }), {
      version: '2026-12-05',
      url: 'https://satsgate.org/terms',
      line: TERMS_COPY.newAccount,
    })
    assert.equal(termsView({ ...base, terms_can_charge: true, terms_grace_until: '2026-12-19' }).line, graceLine('2026-12-19'))
    assert.equal(
      graceLine('2026-12-19'),
      'Accept the terms by the end of 2026-12-19 UTC to keep charging.',
    )
    assert.equal(termsView({ ...base, terms_can_charge: false, terms_grace_until: '2026-12-19' }).line, TERMS_COPY.paused)
    assert.equal(termsView({ ...base, terms_url: 'javascript:alert(1)' }).url, TERMS_URL)
  })

  test('Continue needs the wallet box, and the terms box when it is shown', () => {
    const view = { version: '2026-12-05', url: TERMS_URL, line: TERMS_COPY.newAccount }
    assert.equal(canContinue({ walletChecked: true, termsChecked: false, view: null, busy: false }), true)
    assert.equal(canContinue({ walletChecked: true, termsChecked: false, view, busy: false }), false)
    assert.equal(canContinue({ walletChecked: false, termsChecked: true, view, busy: false }), false)
    assert.equal(canContinue({ walletChecked: true, termsChecked: true, view, busy: false }), true)
    assert.equal(canContinue({ walletChecked: true, termsChecked: true, view, busy: true }), false)
  })

  test('verify sends accept_terms only when the box was checked', async () => {
    assert.deepEqual(verifyBody('0xabc', '0xsig', null), { address: '0xabc', signature: '0xsig' })
    assert.deepEqual(verifyBody('0xabc', '0xsig', '2026-12-05'), {
      address: '0xabc',
      signature: '0xsig',
      accept_terms: '2026-12-05',
    })
    const sent = []
    const original = globalThis.fetch
    globalThis.fetch = async (path, init) => {
      sent.push({ path, body: JSON.parse(init.body) })
      return new Response(JSON.stringify({ ok: true, terms_accepted: true, terms_version: '2026-12-05' }), { status: 200 })
    }
    try {
      await postVerify('sgc_token', '0xabc', '0xsig', '2026-12-05')
    } finally {
      globalThis.fetch = original
    }
    assert.equal(sent[0].path, '/v1/connect/evm/verify')
    assert.equal(sent[0].body.accept_terms, '2026-12-05')
  })

  test('success says the terms were accepted, and a version change has its own message', () => {
    assert.equal(acceptedLine({ terms_accepted: true, terms_version: '2026-12-05' }, '2026-12-05'), 'Terms accepted (version 2026-12-05).')
    assert.equal(acceptedLine({ terms_accepted: true, terms_version: '2026-12-05' }, null), null)
    assert.equal(acceptedLine({ terms_accepted: false }, '2026-12-05'), null)
    assert.match(ERROR_MESSAGES.terms_version_mismatch, /new connect link/)
  })

  test('the terms box names the terms and links to them', () => {
    assert.equal(TERMS_COPY.link, 'Satsgate terms')
    assert.equal(TERMS_URL, 'https://satsgate.org/terms')
  })
})
