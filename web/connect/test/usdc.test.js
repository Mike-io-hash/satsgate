import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { describe, test } from 'node:test'
import { fileURLToPath } from 'node:url'

import { COPY, ERROR_MESSAGES } from '../src/copy.js'
import {
  challengeBody,
  initialResumeUsdc,
  messageHasResumeAction,
  reviewLine,
  sitesPhrase,
  successBlocks,
  usdcCardModel,
  usdcCardShown,
} from '../src/usdc.js'

const CURRENT = '0x862E9Fd82d2AC9D3938051C29e65Eb9C71923010'
const OTHER = '0x1111111111111111111111111111111111111111'
const BANNED = [/anonymous/i, /commission/i, /battle tested/i, /battle-tested/i, /it just works/i]

function info(on, paused, address = CURRENT) {
  return {
    current_payee_evm_address: address,
    current_payee_evm_verified: true,
    usdc_sites_on: on,
    usdc_sites_paused: paused,
  }
}

describe('card visibility', () => {
  test('paused sites show the card, and the same address with every site on does not', () => {
    assert.equal(usdcCardShown(info(0, 2), CURRENT), true)
    assert.equal(usdcCardShown(info(3, 0), OTHER), true)
    assert.equal(usdcCardShown(info(3, 0), CURRENT), false)
    assert.equal(usdcCardShown(info(3, 0), CURRENT.toLowerCase()), false)
    assert.equal(usdcCardShown(info(0, 0), OTHER), false)
  })

  test('the box starts ticked', () => {
    assert.equal(initialResumeUsdc, true)
  })
})

describe('card text', () => {
  test('paused, keep-on, and mixed states, singular and plural', () => {
    const paused = usdcCardModel(info(0, 1), CURRENT)
    assert.equal(paused.text, 'USDC is off on your site.')
    assert.equal(paused.label, 'Turn USDC back on for my site')
    const pausedMany = usdcCardModel(info(0, 2), OTHER)
    assert.equal(pausedMany.text, 'USDC is off on your 2 sites.')
    assert.equal(pausedMany.label, 'Turn USDC back on for my 2 sites')

    const keep = usdcCardModel(info(1, 0), OTHER)
    assert.equal(keep.text, 'A different address turns USDC off on your site until you turn it back on.')
    assert.equal(keep.label, 'Keep USDC on for my site with this new address')
    const keepMany = usdcCardModel(info(4, 0), OTHER)
    assert.equal(keepMany.label, 'Keep USDC on for my 4 sites with this new address')

    const mixed = usdcCardModel(info(2, 3), OTHER)
    assert.equal(
      mixed.text,
      'A different address turns USDC off on your 2 sites that have it on. 3 more are already off.',
    )
    assert.equal(mixed.label, 'Turn USDC back on for my 5 sites')
    assert.equal(mixed.n, 5)
    const mixedOne = usdcCardModel(info(1, 1), OTHER)
    assert.equal(mixedOne.text, 'A different address turns USDC off on your site that has it on. 1 more is already off.')
    assert.equal(COPY.usdcCardTitle, 'USDC on your sites')
    assert.equal(COPY.usdcHelp, 'Your signature covers this, once.')
  })
})

describe('review line and request body', () => {
  test('the review line follows the tick, and a hidden card adds nothing', () => {
    const shown = usdcCardModel(info(2, 0), OTHER)
    assert.equal(reviewLine(shown, true), 'This message also asks Satsgate to turn USDC on for your 2 sites.')
    assert.equal(reviewLine(shown, false), 'USDC stays off on your 2 sites.')
    assert.equal(reviewLine(usdcCardModel(info(2, 0), CURRENT), true), '')
    assert.equal(reviewLine(usdcCardModel(info(1, 0), OTHER), true), 'This message also asks Satsgate to turn USDC on for your site.')
  })

  test('resume_usdc is sent only when the card is shown and ticked', () => {
    assert.deepEqual(challengeBody({ shown: true, resumeUsdc: true }), { resumeUsdc: true })
    assert.deepEqual(challengeBody({ shown: true, resumeUsdc: false }), { resumeUsdc: false })
    assert.deepEqual(challengeBody({ shown: false, resumeUsdc: true }), { resumeUsdc: false })
    assert.equal(initialResumeUsdc, true)
  })

  test('Back and a stale retry keep the stored choice', () => {
    const choice = { resumeUsdc: false, checked: true, emailDraft: 'a@b.co' }
    const afterBack = { ...choice, view: 'confirm' }
    const retry = challengeBody({ shown: true, resumeUsdc: afterBack.resumeUsdc })
    assert.equal(afterBack.resumeUsdc, false)
    assert.equal(afterBack.checked, true)
    assert.equal(retry.resumeUsdc, false)
  })
})

describe('success text', () => {
  test('on, partial, unfunded, off, blocked, and untouched come from the result fields', () => {
    const live = successBlocks({ usdc_resumed_live: 2, usdc_resumed_test: 0, usdc_not_resumed: 0, usdc_paused: 0, usdc_dead_sites: 0, usdc_funded: true, usdc_blocked: null, rails_cleared: true })
    assert.equal(live[0].title, 'USDC is on for 2 sites')
    assert.deepEqual(live[0].lines, ['2 live: buyers pay USDC on Base.', 'Buyers see this within a minute.'])
    assert.equal(live.length, 1)

    const testOnly = successBlocks({ usdc_resumed_live: 0, usdc_resumed_test: 1, usdc_not_resumed: 0, usdc_paused: 0, usdc_dead_sites: 0, usdc_funded: null, usdc_blocked: null })
    assert.equal(testOnly[0].title, 'USDC is on for 1 site')
    assert.equal(testOnly[0].lines[0], '1 in test mode: test USDC on Base Sepolia, no real money.')

    const mixed = successBlocks({ usdc_resumed_live: 1, usdc_resumed_test: 1, usdc_not_resumed: 0, usdc_paused: 0, usdc_dead_sites: 0, usdc_funded: true, usdc_blocked: null })
    assert.deepEqual(mixed[0].lines.slice(0, 2), [
      '1 live: buyers pay USDC on Base.',
      '1 in test mode: test USDC on Base Sepolia, no real money.',
    ])

    const partial = successBlocks({ usdc_resumed_live: 0, usdc_resumed_test: 1, usdc_not_resumed: 1, usdc_paused: 1, usdc_dead_sites: 0, usdc_funded: null, usdc_blocked: null })
    assert.equal(partial[1].text, '1 site stayed off: live USDC is not available on this server.')
    const partialMany = successBlocks({ usdc_resumed_live: 0, usdc_resumed_test: 1, usdc_not_resumed: 2, usdc_paused: 2, usdc_dead_sites: 0, usdc_funded: null, usdc_blocked: null })
    assert.equal(partialMany[1].text, '2 sites stayed off: live USDC is not available on this server.')

    const unfunded = successBlocks({ usdc_resumed_live: 1, usdc_resumed_test: 0, usdc_not_resumed: 0, usdc_paused: 0, usdc_dead_sites: 0, usdc_funded: false, usdc_blocked: null })
    assert.match(unfunded[1].lines[0], /prepaid balance is empty/)
    assert.match(unfunded[1].lines[0], /POST \/v1\/topup\/lightning/)

    const off = successBlocks({ usdc_resumed_live: 0, usdc_resumed_test: 0, usdc_not_resumed: 0, usdc_paused: 2, usdc_dead_sites: 0, usdc_funded: null, usdc_blocked: null, rails_cleared: true })
    assert.equal(off[0].title, 'USDC is off on 2 sites')
    assert.equal(off[0].lines[0], 'Buyers cannot pay those sites with USDC.')
    assert.equal(off[0].lines.some((line) => line.includes('of them')), false)
    assert.match(off[0].lines.join('\n'), /Turn USDC back on/)

    const dead = successBlocks({ usdc_resumed_live: 0, usdc_resumed_test: 0, usdc_not_resumed: 0, usdc_paused: 1, usdc_dead_sites: 1, usdc_funded: null, usdc_blocked: null })
    assert.equal(dead[0].title, 'USDC is off on 1 site')
    assert.equal(dead[0].lines[0], 'Buyers cannot pay that site with USDC.')
    assert.equal(dead[0].lines[1], 'That site accepts no payment until USDC is on.')
    const oneOf = successBlocks({ usdc_resumed_live: 0, usdc_resumed_test: 0, usdc_not_resumed: 0, usdc_paused: 3, usdc_dead_sites: 1, usdc_funded: null, usdc_blocked: null })
    assert.equal(oneOf[0].lines[1], '1 of them accepts no payment until USDC is on.')
    const twoOf = successBlocks({ usdc_resumed_live: 0, usdc_resumed_test: 0, usdc_not_resumed: 0, usdc_paused: 3, usdc_dead_sites: 2, usdc_funded: null, usdc_blocked: null })
    assert.equal(twoOf[0].lines[1], '2 of them accept no payment until USDC is on.')

    const flagged = successBlocks({ usdc_resumed_live: 0, usdc_resumed_test: 0, usdc_not_resumed: 0, usdc_paused: 1, usdc_dead_sites: 0, usdc_funded: null, usdc_blocked: 'payee_flagged' })
    assert.match(flagged.at(-1).lines[0], /payout address is blocked/)
    const suspended = successBlocks({ usdc_resumed_live: 0, usdc_resumed_test: 0, usdc_not_resumed: 0, usdc_paused: 0, usdc_dead_sites: 0, usdc_funded: null, usdc_blocked: 'account_suspended' })
    assert.match(suspended[0].lines[0], /this account is suspended/)

    const untouched = successBlocks({ usdc_resumed_live: 0, usdc_resumed_test: 0, usdc_not_resumed: 0, usdc_paused: 0, usdc_dead_sites: 0, usdc_funded: null, usdc_blocked: null, rails_cleared: true })
    assert.deepEqual(untouched, [])

    const legacy = successBlocks({ rails_cleared: true, payee_evm_address: CURRENT })
    assert.equal(legacy[0].lines[0], COPY.railsCleared)
    assert.equal(sitesPhrase(1), '1 site')
  })
})

describe('the two steps to turn USDC back on', () => {
  const base = {
    usdc_resumed_live: 0,
    usdc_resumed_test: 0,
    usdc_not_resumed: 0,
    usdc_paused: 2,
    usdc_dead_sites: 0,
    usdc_funded: null,
    usdc_blocked: null,
  }
  const STEP = /Create a new connect link/

  test('shown when a new signature could turn the sites on', () => {
    assert.match(successBlocks(base)[0].lines.join('\n'), STEP)
  })

  test('not shown for a blocked payee or a suspended account, which still say USDC is off', () => {
    for (const reason of ['payee_flagged', 'account_suspended']) {
      const blocks = successBlocks({ ...base, usdc_blocked: reason })
      const off = blocks.find((block) => block.title === 'USDC is off on 2 sites')
      assert.ok(off)
      assert.equal(STEP.test(off.lines.join('\n')), false)
      assert.match(blocks.at(-1).lines[0], /^(USDC stays off: |Paid service is paused for this account)/)
    }
  })

  test('not shown when every site that is still off is held back by mainnet being off', () => {
    const blocks = successBlocks({ ...base, usdc_resumed_test: 1, usdc_not_resumed: 2 })
    const off = blocks.find((block) => block.title === 'USDC is off on 2 sites')
    assert.equal(STEP.test(off.lines.join('\n')), false)
    assert.ok(blocks.some((block) => block.text === '2 sites stayed off: live USDC is not available on this server.'))
  })

  test('shown when only some of the sites that are off are held back by mainnet', () => {
    const blocks = successBlocks({ ...base, usdc_paused: 3, usdc_not_resumed: 1 })
    const off = blocks.find((block) => block.title === 'USDC is off on 3 sites')
    assert.match(off.lines.join('\n'), STEP)
  })
})

describe('errors and public words', () => {
  test('payee_not_allowed and the connect link error name the next step', () => {
    assert.match(ERROR_MESSAGES.payee_not_allowed, /cannot be used with Satsgate/)
    assert.match(ERROR_MESSAGES.payee_not_allowed, /SUPPORT\.md/)
    assert.match(ERROR_MESSAGES.connect_link_invalid, /using your account key or a machine key\.$/)
  })

  test('a listed address at connect uses the paused seller message', () => {
    assert.equal(ERROR_MESSAGES.paid_service_paused, COPY.blockedBefore)
    assert.match(ERROR_MESSAGES.paid_service_paused, /Paid service is paused/)
    assert.match(ERROR_MESSAGES.paid_service_paused, /SUPPORT\.md/)
    assert.equal(/sanction/i.test(ERROR_MESSAGES.paid_service_paused), false)
  })

  test('new strings are present and free of banned words', () => {
    const blob = [
      COPY.currentWithCardAfter,
      COPY.usdcCardTitle,
      COPY.usdcHelp,
      COPY.back,
      ERROR_MESSAGES.payee_not_allowed,
      ERROR_MESSAGES.paid_service_paused,
      ERROR_MESSAGES.connect_link_invalid,
      JSON.stringify(successBlocks({
        usdc_resumed_live: 1,
        usdc_resumed_test: 1,
        usdc_not_resumed: 1,
        usdc_paused: 1,
        usdc_dead_sites: 1,
        usdc_funded: false,
        usdc_blocked: 'payee_flagged',
      })),
    ].join('\n')
    for (const pattern of BANNED) assert.equal(pattern.test(blob), false, String(pattern))
    assert.equal(messageHasResumeAction('Expires: 1\nAction: turn USDC back on for the sites that had it on\n'), true)
    assert.equal(COPY.currentWithCardAfter.includes('turns USDC off'), false)
    assert.equal(COPY.currentAfter.includes('turns USDC off'), true)
  })

  test('the page reads the choice from state', async () => {
    const main = await readFile(fileURLToPath(new URL('../src/main.js', import.meta.url)), 'utf8')
    const request = main.slice(main.indexOf('async function requestChallenge'), main.indexOf('async function signMessage'))
    assert.equal(request.includes('state.resumeUsdc'), true)
    assert.equal(request.includes('challengeBody'), true)
    assert.equal(request.includes('querySelector'), false)
    assert.equal(request.includes('resume-usdc'), false)
    assert.equal(main.includes('resumeUsdc: initialResumeUsdc'), true)
    assert.equal(main.includes('successView'), true)
    const confirm = main.slice(main.indexOf('function renderConfirm'), main.indexOf('function emailBlock'))
    const card = confirm.indexOf('usdcCard()')
    const tick = confirm.indexOf('COPY.checkbox')
    const question = confirm.indexOf('COPY.question')
    assert.ok(question < card && card < tick)
    const review = main.slice(main.indexOf('function renderReview'), main.indexOf('function renderSuccess'))
    assert.ok(review.indexOf('reviewLine') < review.indexOf('textarea'))
    assert.equal(review.includes('COPY.back'), true)
  })
})

test('a refused region shows the next step, not a generic error', () => {
  assert.equal(
    ERROR_MESSAGES.region_unavailable,
    "Requests from this region or from Tor aren't accepted. Nothing changed. See https://satsgate.org/terms",
  )
  assert.equal(/sanction|cuba|iran|korea/i.test(ERROR_MESSAGES.region_unavailable), false)
})
