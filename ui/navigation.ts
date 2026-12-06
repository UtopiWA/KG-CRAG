export type WorkbenchView = 'chat' | 'library' | 'knowledge' | 'graph-build'
export interface WorkbenchRoute { view: WorkbenchView; conversationId?: string; constructionId?: string; paperId?: string }
export function readRoute(hash: string): WorkbenchRoute {
  const [path, search = ''] = hash.split('?'), query = new URLSearchParams(search)
  const id = (name: string) => { const value = query.get(name); return value && /^[a-zA-Z0-9_-]{1,80}$/.test(value) ? value : undefined }
  if (path === '#/library') return { view: 'library', paperId: query.get('paper')?.slice(0, 160) || undefined }
  if (path === '#/knowledge') return { view: 'knowledge' }
  if (path === '#/knowledge/build') return { view: 'graph-build', constructionId: id('build') }
  return { view: 'chat', conversationId: path === '#/chat' ? id('conversation') : undefined }
}
export function routeHash(route: WorkbenchRoute): string {
  const query = new URLSearchParams()
  if (route.view === 'chat' && route.conversationId) query.set('conversation', route.conversationId)
  if (route.view === 'graph-build' && route.constructionId) query.set('build', route.constructionId)
  if (route.view === 'library' && route.paperId) query.set('paper', route.paperId)
  const path = route.view === 'graph-build' ? 'knowledge/build' : route.view
  return `#/${path}${query.size ? '?' + query : ''}`
}
