import { COPY } from './copy.js'

export function cardView({ h, model, checked, onChange }) {
  if (!model || !model.shown) return null
  const box = h('input', {
    type: 'checkbox',
    id: 'resume-usdc',
    'aria-describedby': 'usdc-card-text usdc-card-help',
  })
  box.checked = Boolean(checked)
  box.addEventListener('change', () => onChange(box.checked))
  return h('div', { class: 'usdc-card', id: 'usdc-card', role: 'group', 'aria-labelledby': 'usdc-card-title' }, [
    h('p', { class: 'title', id: 'usdc-card-title' }, [COPY.usdcCardTitle]),
    h('p', { id: 'usdc-card-text' }, [model.text]),
    h('label', { class: 'check' }, [box, h('span', {}, [model.label])]),
    h('p', { class: 'helper', id: 'usdc-card-help' }, [COPY.usdcHelp]),
  ])
}
