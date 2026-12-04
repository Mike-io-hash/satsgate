import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { describe, test } from 'node:test'
import { fileURLToPath } from 'node:url'

import { COPY } from '../src/copy.js'
import { usdcCardModel } from '../src/usdc.js'

function h(tag, props, children) {
  return {
    tag,
    props: props || {},
    children: (children || []).filter((child) => child != null),
    checked: false,
    listeners: {},
    addEventListener(name, fn) {
      this.listeners[name] = fn
    },
  }
}

function textOf(node) {
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  return (node.children || []).map(textOf).join('')
}

function walk(node, visit) {
  if (!node || typeof node !== 'object') return
  visit(node)
  for (const child of node.children || []) walk(child, visit)
}

const resumed = {
  payee_evm_address: '0x862E9Fd82d2AC9D3938051C29e65Eb9C71923010',
  usdc_resumed_live: 0,
  usdc_resumed_test: 2,
  usdc_not_resumed: 0,
  usdc_paused: 0,
  usdc_dead_sites: 0,
  usdc_funded: null,
  usdc_blocked: null,
}

describe('success screen', () => {
  test('a resumed result renders Verified, the address and the USDC note', async () => {
    const { successView } = await import('../src/success-view.js')
    const formatAddress = (value) => `ADDR:${value}`
    const root = successView({ h, formatAddress, result: resumed })
    assert.equal(root.tag, 'section')
    assert.equal(textOf(root.children[0]), COPY.verified)
    const address = root.children.find((node) => node.props && node.props.class === 'addr verified')
    assert.equal(textOf(address), formatAddress(resumed.payee_evm_address))
    const text = textOf(root)
    assert.match(text, /USDC is on for 2 sites/)
    assert.match(text, /Buyers see this within a minute\./)
    assert.equal(textOf(root.children.at(-1)), COPY.closePage)
  })

  test('an off result and a blocked result render their warnings', async () => {
    const { successView } = await import('../src/success-view.js')
    const off = successView({
      h,
      formatAddress: (value) => String(value || ''),
      result: {
        payee_evm_address: '0x1111111111111111111111111111111111111111',
        usdc_resumed_live: 0,
        usdc_resumed_test: 0,
        usdc_not_resumed: 0,
        usdc_paused: 2,
        usdc_dead_sites: 0,
        usdc_funded: null,
        usdc_blocked: null,
      },
    })
    assert.match(textOf(off), /USDC is off on 2 sites/)
    const blocked = successView({
      h,
      formatAddress: (value) => String(value || ''),
      result: {
        payee_evm_address: '0x1111111111111111111111111111111111111111',
        usdc_resumed_live: 0,
        usdc_resumed_test: 0,
        usdc_not_resumed: 0,
        usdc_paused: 2,
        usdc_dead_sites: 0,
        usdc_funded: null,
        usdc_blocked: 'account_suspended',
      },
    })
    assert.match(textOf(blocked), /this account is suspended/)
  })

  test('a result without the new fields still renders, with the old warning', async () => {
    const { successView } = await import('../src/success-view.js')
    const cleared = successView({
      h,
      formatAddress: (value) => String(value || ''),
      result: { rails_cleared: true, payee_evm_address: '0x1111111111111111111111111111111111111111' },
    })
    assert.match(textOf(cleared), new RegExp(COPY.verified.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))
    assert.match(textOf(cleared), /USDC was turned off on your sites because the address changed/)
    const kept = successView({
      h,
      formatAddress: (value) => String(value || ''),
      result: { rails_cleared: false, payee_evm_address: '0x1111111111111111111111111111111111111111' },
    })
    assert.equal(textOf(kept).includes(COPY.railsCleared), false)
  })

  test('a contract wallet adds its hint', async () => {
    const { successView } = await import('../src/success-view.js')
    const root = successView({
      h,
      formatAddress: (value) => String(value || ''),
      result: { ...resumed, payee_evm_kind: 'contract' },
    })
    assert.match(textOf(root), /smart-contract wallet on Base/)
    assert.equal(textOf(root).includes(COPY.contractWallet), true)
  })

  test('no local declaration hides a top-level function of main.js', async () => {
    const source = await readFile(fileURLToPath(new URL('../src/main.js', import.meta.url)), 'utf8')
    const names = [...source.matchAll(/^(?:async )?function ([A-Za-z_$][\w$]*)\(/gm)].map((match) => match[1])
    assert.ok(names.includes('blocks') && names.includes('h'))
    const hidden = names.filter((name) => new RegExp(`\\b(?:const|let|var)\\s+${name.replace(/\$/g, '\\$')}\\b`).test(source))
    assert.deepEqual(hidden, [])
  })
})

describe('usdc card', () => {
  test('the card is a labelled group and the checkbox is described by its text', async () => {
    const { cardView } = await import('../src/card-view.js')
    const model = usdcCardModel(
      {
        current_payee_evm_address: '0x1111111111111111111111111111111111111111',
        usdc_sites_on: 2,
        usdc_sites_paused: 0,
      },
      '0x2222222222222222222222222222222222222222',
    )
    let chosen = null
    const card = cardView({
      h,
      model,
      checked: true,
      onChange: (value) => {
        chosen = value
      },
    })
    assert.equal(card.props.role, 'group')
    const labelled = []
    walk(card, (node) => {
      if (node.props && node.props.id === card.props['aria-labelledby']) labelled.push(node)
    })
    assert.equal(labelled.length, 1)
    assert.equal(textOf(labelled[0]), 'USDC on your sites')
    const box = []
    walk(card, (node) => {
      if (node.props && node.props.id === 'resume-usdc') box.push(node)
    })
    assert.equal(box.length, 1)
    assert.equal(box[0].checked, true)
    for (const id of String(box[0].props['aria-describedby']).split(' ')) {
      const found = []
      walk(card, (node) => {
        if (node.props && node.props.id === id) found.push(node)
      })
      assert.equal(found.length, 1, id)
    }
    box[0].checked = false
    box[0].listeners.change()
    assert.equal(chosen, false)
    assert.equal(cardView({ h, model: { shown: false }, checked: true, onChange: () => {} }), null)
  })
})

describe('paused paid service', () => {
  test('a flagged account gets "Address saved" and the paused message with the next step', async () => {
    const { successView } = await import('../src/success-view.js')
    const root = successView({
      h,
      formatAddress: (value) => String(value || ''),
      result: {
        payee_evm_address: '0x1111111111111111111111111111111111111111',
        payee_flagged: true,
        usdc_resumed_live: 0,
        usdc_resumed_test: 0,
        usdc_not_resumed: 0,
        usdc_paused: 0,
        usdc_dead_sites: 0,
        usdc_funded: null,
        usdc_blocked: null,
      },
    })
    assert.equal(textOf(root.children[0]), COPY.savedTitle)
    assert.notEqual(COPY.savedTitle, COPY.verified)
    const text = textOf(root)
    assert.match(text, /Paid service is paused for this account/)
    assert.match(text, /Next step: contact Satsgate support/)
    assert.doesNotMatch(text, /sanction/i)
  })

  test('an unflagged result keeps "Verified ✓"', async () => {
    const { successView } = await import('../src/success-view.js')
    const root = successView({
      h,
      formatAddress: (value) => String(value || ''),
      result: { ...resumed, payee_flagged: false },
    })
    assert.equal(textOf(root.children[0]), COPY.verified)
  })
})
