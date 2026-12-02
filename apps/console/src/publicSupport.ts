import { uuid } from './inboxPrivate';

export type SupportLocation = { workspace: string; account: string; publication: string };
type SupportPage = 'chat' | 'help' | 'portal';

export function readSupportLocation(path: string, page: SupportPage): SupportLocation | null {
  const fields = path.split('/');
  const [, view, workspace, account, publication] = fields;
  return fields.length === 5 && view === page && uuid(workspace) && uuid(account) && uuid(publication)
    ? { workspace: workspace.toLowerCase(), account: account.toLowerCase(), publication: publication.toLowerCase() } : null;
}

export function supportPath(location: SupportLocation, page: SupportPage) {
  return `/${page}/${location.workspace}/${location.account}/${location.publication}`;
}

export function supportRequestPath(location: SupportLocation, request: string) {
  return `${supportPath(location, 'chat')}?${new URLSearchParams({ request })}`;
}

export function webChatApiPath(location: SupportLocation) {
  return `/v1/web-chat/${location.workspace}/${location.account}/${location.publication}`;
}
