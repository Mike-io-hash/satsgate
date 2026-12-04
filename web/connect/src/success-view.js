import { COPY } from './copy.js'
import { successBlocks } from './usdc.js'

function successNode(h, block) {
  if (block.kind === 'line') return h('p', {}, [block.text])
  const nodes = []
  if (block.title) nodes.push(h('span', { class: 'title' }, [block.title]))
  for (const line of block.lines || []) nodes.push(h('span', { class: 'line' }, [line]))
  return h('div', { class: block.kind === 'warning' ? 'warning' : 'note' }, nodes)
}

export function successView({ h, formatAddress, result }) {
  const address = result && result.payee_evm_address
  const items = successBlocks(result).map((block) => {
    if (block.lines && block.lines[0] === COPY.railsCleared) {
      return h('p', { class: 'warning' }, [COPY.railsCleared])
    }
    return successNode(h, block)
  })
  return h('section', {}, [
    h('h2', {}, [result && result.payee_flagged === true ? COPY.savedTitle : COPY.verified]),
    h('p', { class: 'addr verified' }, [formatAddress(address)]),
    result && result.payee_evm_kind === 'contract' ? h('p', { class: 'hint' }, [COPY.contractWallet]) : null,
    ...items,
    h('p', {}, [COPY.closePage]),
  ])
}
