const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export type WorkspaceView = 'access' | 'messages' | 'inbox' | 'billing';

export function readWorkspaceLocation() {
  const query = new URL(window.location.href).searchParams;
  const workspace = query.get('workspace') ?? '';
  const account = query.get('account') ?? '';
  return {
    workspaceId: uuid.test(workspace) ? workspace : '',
    accountId: uuid.test(account) ? account : '',
    view: query.get('view') === 'messages' ? 'messages' as const : query.get('view') === 'inbox' ? 'inbox' as const : query.get('view') === 'billing' ? 'billing' as const : 'access' as const,
  };
}

export function saveWorkspaceLocation(workspace = '', account = '', view: WorkspaceView = 'access') {
  const url = new URL(window.location.href);
  for (const name of ['workspace', 'account', 'view']) url.searchParams.delete(name);
  // IDs are only navigation hints. Callers must first check membership/account
  // lists; no token, email, session ID, or other secret is put in the URL.
  if (workspace && uuid.test(workspace)) {
    url.searchParams.set('workspace', workspace);
    if (account && uuid.test(account)) url.searchParams.set('account', account);
    url.searchParams.set('view', view);
  }
  window.history.replaceState(null, '', url.pathname + url.search + url.hash);
}
