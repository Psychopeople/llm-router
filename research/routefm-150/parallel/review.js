// Each panel has its own denominator and V4 version. All arithmetic is in nanodollars.
for (const panel of document.querySelectorAll('details.matrix')) {
  const [names, records] = JSON.parse(panel.querySelector('script[type="application/json"]').textContent)
  const rows = [...panel.querySelectorAll('tbody tr')]
  const select = panel.querySelector('select')
  const out = panel.querySelector('output')
  function render() {
    const choice = select.value
    const totals = names.map(() => [0, 0])
    let n = 0
    records.forEach(([shared, ...arms], i) => {
      const different = arms.some(([ok]) => ok !== arms[0][0])
      const visible = choice === 'all' || (choice === 'diff' && different) ||
        (choice === 'common' && arms.every(([ok]) => ok)) || (choice === 'shared' && shared) ||
        (choice.startsWith('omit-') && choice !== 'omit-' + i)
      rows[i].classList.toggle('diff', different)
      rows[i].hidden = !visible
      if (!visible) return
      ++n
      for (const [index,[ok, nano]] of arms.entries()) {
        totals[index][0] += ok
        totals[index][1] += nano
      }
    })
    out.replaceChildren()
    if (n === 0) {
      out.textContent = '没有匹配的题目'
      return
    }
    totals.forEach(([ok,amount],i) => {
      const cell = document.createElement('span')
      const change = 100 * (amount / totals[0][1] - 1)
      cell.textContent = names[i] + '　' + ok + '/' + n + ' 通过　$' + (amount/1e9).toFixed(6) +
        (i ? '（' + (change>0?'+':'') + change.toFixed(2) + '%）' : '')
      out.append(cell)
    })
  }
  select.addEventListener('change',render)
  render()
}

document.querySelectorAll('[data-shared]').forEach(link => link.addEventListener('click', () => {
  q.value = ''
  f.selectedIndex = 4
  refresh()
}))
for (const link of document.querySelectorAll('[data-pair]')) {
  link.addEventListener('click', () => {
    const panel = document.getElementById('pairs-' + link.dataset.pair)
    panel.open = true
    const select = panel.querySelector('select')
    select.value = 'shared'
    select.dispatchEvent(new Event('change'))
  })
}
function revealPanel() {
  const panel = document.getElementById(location.hash.slice(1))
  if (panel?.matches('details.matrix')) panel.open = true
}
window.addEventListener('hashchange', revealPanel)
revealPanel()

const nav = document.querySelector('nav')
function route(){
  const key=location.hash.slice(1)
  const target=document.getElementById(key)
  const group=target?.closest('[data-study]')?.dataset.study
  const all=key==='all'
  document.body.classList.toggle('reading',!!group)
  document.body.classList.toggle('full',all)
  document.querySelectorAll('[data-study]').forEach(el=>{
    el.classList.toggle('away',!all && el.dataset.study!==group)
  })
  document.querySelectorAll('[data-group]').forEach(el=>{
    el.classList.toggle('chosen',el.dataset.group===group)
  })
  const current=nav.querySelector('.chosen .group-link')
  document.getElementById('current').textContent=current?.textContent || ''
  document.title='Agent Router · '+(current?.textContent || '研究总览')
  if(target)target.scrollIntoView({block:'start'})
  else window.scrollTo(0,0)
  active=null
  highlight()
}
window.addEventListener('hashchange',route)
const content = [...document.querySelectorAll('.chapter[id], article[id]')]
let active
function highlight() {
  const threshold = Math.min(innerHeight * 0.3, 205)
  const item = content.filter(e => e.getClientRects().length && e.getBoundingClientRect().top <= threshold).pop()
  const hash = item ? '#' + item.id : '#top'
  if (hash === active) return
  active = hash
  nav.querySelectorAll('a').forEach(a => {
    const on = a.hash === hash
    a.classList.toggle('active', on)
    if (on) a.setAttribute('aria-current', 'location')
    else a.removeAttribute('aria-current')
    if (on && innerWidth > 950 && !a.classList.contains('quick') && !nav.matches(':hover')) {
      const y = a.getBoundingClientRect().top - nav.getBoundingClientRect().top
      if (y < 0 || y + a.offsetHeight > nav.clientHeight)
        nav.scrollTop += y - nav.clientHeight / 3
    }
  })
}
window.addEventListener('scroll', highlight, {passive:true})
window.addEventListener('resize', highlight)
route()

let openedForPrint = []
window.addEventListener('beforeprint',() => {
  openedForPrint = [...document.querySelectorAll('details.matrix:not([open]), details.scope-note:not([open])')]
  openedForPrint.forEach(el => { el.open = true })
})
window.addEventListener('afterprint',() => {
  openedForPrint.forEach(el => { el.open = false })
  openedForPrint = []
})
