import { confirmEmailSentence, COPY } from './copy.js'

// The alert-email confirmation screen. It does not import AppKit, it does not
// show the wallet page, and it does not confirm on load: the button is the
// only way to POST.

const RETRY = new Set(['unreachable', 'rate_limited'])

export function emailConfirmFailure(error, previous) {
  const code = error && error.code
  if (RETRY.has(code)) {
    const pending = previous && previous.pending
    return {
      retry: true,
      showButton: Boolean(pending),
      pending: pending || null,
      clientId: previous && previous.clientId,
    }
  }
  return { invalid: true }
}

export function confirmView(state) {
  if (!state || state.invalid) {
    return {
      heading: null,
      body: COPY.emailLinkInvalid,
      next: COPY.emailLinkNext,
      button: null,
      note: null,
      never: null,
    }
  }
  if (state.retry) {
    return {
      heading: null,
      body: COPY.emailConfirmRetry,
      next: null,
      button: state.showButton ? COPY.emailConfirmButton : null,
      note: null,
      never: null,
    }
  }
  if (state.done) {
    return {
      heading: null,
      body: `✓ Email confirmed. Security alerts are on for Satsgate account #${state.clientId}.`,
      next: 'You can close this page.',
      button: null,
      note: null,
      never: null,
    }
  }
  if (state.loading || !state.pending) {
    return { heading: null, body: COPY.loading, next: null, button: null, note: null, never: null }
  }
  return {
    heading: COPY.emailConfirmHeading,
    body: confirmEmailSentence(state.pending, state.clientId),
    next: null,
    button: COPY.emailConfirmButton,
    note: COPY.emailConfirmNote,
    never: COPY.neverAsk,
  }
}

export function renderEmailPage(document, root, view, onConfirm) {
  document.title = COPY.emailConfirmTitle
  const main = document.createElement('main')
  main.className = 'email-confirm'
  const brand = document.createElement('p')
  brand.className = 'brand'
  brand.textContent = 'Satsgate'
  main.append(brand)
  if (view.heading) {
    const heading = document.createElement('h1')
    heading.textContent = view.heading
    main.append(heading)
  }
  if (view.body) {
    const body = document.createElement('p')
    body.textContent = view.body
    main.append(body)
  }
  if (view.next) {
    const next = document.createElement('p')
    next.textContent = view.next
    main.append(next)
  }
  if (view.button) {
    const button = document.createElement('button')
    button.type = 'button'
    button.className = 'primary confirm-email'
    button.textContent = view.button
    button.addEventListener('click', onConfirm)
    main.append(button)
  }
  if (view.note) {
    const note = document.createElement('p')
    note.className = 'hint'
    note.textContent = view.note
    main.append(note)
  }
  if (view.never) {
    const never = document.createElement('p')
    never.className = 'never'
    never.textContent = view.never
    main.append(never)
  }
  root.replaceChildren(main)
}

export function renderConfirmScreen(document, root, view, onConfirm) {
  renderEmailPage(document, root, view, onConfirm)
}
