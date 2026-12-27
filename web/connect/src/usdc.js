// The USDC card on the confirm step. Pure helpers so the page and the tests
// share one rule. The signed message, not this module, is what core trusts.

import { COPY } from './copy.js'

export const initialResumeUsdc = true

const ACTION = 'Action: turn USDC back on for the sites that had it on'

export function sameAddress(left, right) {
  if (typeof left !== 'string' || typeof right !== 'string') return false
  const a = left.trim()
  const b = right.trim()
  if (!/^0x[0-9a-fA-F]{40}$/.test(a) || !/^0x[0-9a-fA-F]{40}$/.test(b)) return false
  return a.toLowerCase() === b.toLowerCase()
}

function countOf(info, key) {
  const value = info && info[key]
  const number = Number(value)
  if (!Number.isFinite(number) || number < 0) return 0
  return Math.floor(number)
}

export function deadSentence(paused, dead) {
  if (dead === 1 && paused === 1) return 'That site accepts no payment until USDC is on.'
  if (dead === 1) return '1 of them accepts no payment until USDC is on.'
  return `${dead} of them accept no payment until USDC is on.`
}

export function sitesPhrase(count) {
  const n = Number(count) || 0
  return n === 1 ? '1 site' : `${n} sites`
}

function yourSites(count) {
  const n = Number(count) || 0
  return n === 1 ? 'your site' : `your ${n} sites`
}

export function minePhrase(count) {
  const n = Number(count) || 0
  return n === 1 ? 'my site' : `my ${n} sites`
}

export function usdcCardShown(info, connectedAddress) {
  const paused = countOf(info, 'usdc_sites_paused')
  const on = countOf(info, 'usdc_sites_on')
  if (paused > 0) return true
  if (on > 0 && !sameAddress(info && info.current_payee_evm_address, connectedAddress)) return true
  return false
}

export function usdcCardModel(info, connectedAddress) {
  const on = countOf(info, 'usdc_sites_on')
  const paused = countOf(info, 'usdc_sites_paused')
  const differs = !sameAddress(info && info.current_payee_evm_address, connectedAddress)
  const shown = usdcCardShown(info, connectedAddress)
  const n = paused > 0 && differs ? on + paused : paused > 0 ? paused : on
  let text = ''
  let label = ''
  if (differs && on > 0 && paused > 0) {
    const onText = on === 1 ? 'your site that has it on' : `your ${on} sites that have it on`
    const more = paused === 1 ? '1 more is already off.' : `${paused} more are already off.`
    text = `A different address turns USDC off on ${onText}. ${more}`
  } else if (differs && on > 0) {
    text = `A different address turns USDC off on ${yourSites(on)} until you turn it back on.`
  } else {
    text = `USDC is off on ${yourSites(paused)}.`
  }
  if (paused > 0) label = `Turn USDC back on for ${minePhrase(n)}`
  else label = `Keep USDC on for ${minePhrase(n)} with this new address`
  return { shown, on, paused, differs, n, text, label }
}

export function reviewLine(model, ticked) {
  if (!model || !model.shown) return ''
  const sites = yourSites(model.n)
  if (ticked) return `This message also asks Satsgate to turn USDC on for ${sites}.`
  return `USDC stays off on ${sites}.`
}

export function challengeBody({ shown, resumeUsdc }) {
  return { resumeUsdc: Boolean(shown && resumeUsdc) }
}

export function messageHasResumeAction(message) {
  return String(message || '').split('\n').includes(ACTION)
}

function hasUsdcFields(result) {
  return Boolean(result) && Object.prototype.hasOwnProperty.call(result, 'usdc_resumed_live')
}

export function successBlocks(result) {
  if (!hasUsdcFields(result)) {
    if (result && result.rails_cleared) {
      return [{ kind: 'warning', lines: [COPY.railsCleared] }]
    }
    return []
  }
  const blocks = []
  const live = countOf(result, 'usdc_resumed_live')
  const test = countOf(result, 'usdc_resumed_test')
  const resumed = live + test
  if (resumed > 0) {
    const lines = []
    if (live > 0) lines.push(`${live} live: buyers pay USDC on Base.`)
    if (test > 0) lines.push(`${test} in test mode: test USDC on Base Sepolia, no real money.`)
    lines.push('Buyers see this within a minute.')
    blocks.push({ kind: 'note', title: `USDC is on for ${sitesPhrase(resumed)}`, lines })
  }
  const skipped = countOf(result, 'usdc_not_resumed')
  if (skipped > 0) {
    const lead = skipped === 1 ? '1 site stayed off' : `${skipped} sites stayed off`
    blocks.push({ kind: 'line', text: `${lead}: live USDC is not available on this server.` })
  }
  if (result.usdc_funded === false) {
    blocks.push({
      kind: 'warning',
      lines: [
        "Live USDC payments are refused until you top up: your prepaid balance is empty and this month's free unlocks are used. Top up with POST /v1/topup/lightning or POST /v1/topup/usdc.",
      ],
    })
  }
  if (result.payee_flagged === true) {
    blocks.push({ kind: 'warning', lines: [COPY.blockedBefore] })
  }
  const paused = countOf(result, 'usdc_paused')
  if (paused > 0) {
    const lines = [paused === 1 ? 'Buyers cannot pay that site with USDC.' : 'Buyers cannot pay those sites with USDC.']
    const dead = countOf(result, 'usdc_dead_sites')
    if (dead > 0) lines.push(deadSentence(paused, dead))
    if (!result.usdc_blocked && paused > skipped) {
      lines.push('1. Create a new connect link: POST /v1/client/payee/evm/connect, with your account key or a machine key.')
      lines.push('2. Open it, connect the same wallet, keep "Turn USDC back on" ticked and sign.')
    }
    blocks.push({ kind: 'warning', title: `USDC is off on ${sitesPhrase(paused)}`, lines })
  }
  if (result.usdc_blocked === 'payee_flagged') {
    blocks.push({
      kind: 'warning',
      lines: [COPY.blockedBefore],
    })
  } else if (result.usdc_blocked === 'account_suspended') {
    blocks.push({
      kind: 'warning',
      lines: [
        'USDC stays off: this account is suspended. Write to Satsgate support (see SUPPORT.md in the repository).',
      ],
    })
  }
  return blocks
}
