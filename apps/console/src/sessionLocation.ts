const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export type ConsoleView = 'messages' | 'inbox' | 'reports' | 'billing';
export type WorkspaceView = 'access' | ConsoleView;

export function canViewReports(role?: string, mfaVerified?: boolean) {
  return role === 'admin' || role === 'supervisor' || (role === 'owner' && mfaVerified === true);
}

export function readWorkspaceLocation(): { workspaceId: string; accountId: string; view: WorkspaceView } {
  const query = new URL(window.location.href).searchParams;
  const workspace = query.get('workspace') ?? '';
  const account = query.get('account') ?? '';
  const view = query.get('view');
  return {
    workspaceId: uuid.test(workspace) ? workspace : '',
    accountId: uuid.test(account) ? account : '',
    view: view === 'messages' || view === 'inbox' || view === 'reports' || view === 'billing' ? view : 'access',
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
