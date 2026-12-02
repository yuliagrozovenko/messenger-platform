import { uuid } from './inboxPrivate';

export type SupportLocation = { workspace: string; account: string; publication: string };

export function readSupportLocation(path: string, page: 'chat' | 'help'): SupportLocation | null {
  const fields = path.split('/');
  const [, view, workspace, account, publication] = fields;
  return fields.length === 5 && view === page && uuid(workspace) && uuid(account) && uuid(publication)
    ? { workspace: workspace.toLowerCase(), account: account.toLowerCase(), publication: publication.toLowerCase() } : null;
}

export function supportPath(location: SupportLocation, page: 'chat' | 'help') {
  return `/${page}/${location.workspace}/${location.account}/${location.publication}`;
}
