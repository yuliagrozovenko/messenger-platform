import { expect, type Page } from '@playwright/test';
import { ACCOUNT, WORKSPACE } from './inbox-collaboration-fixture';

// Browser-local protocol simulator. It never launches a listener or returns a
// real capability; stream chunks remain in process memory for the current test.
export async function installFeed(page: Page, automaticReady = false) {
  await page.addInitScript(({ automaticReady }) => {
    const original = window.fetch.bind(window), encoder = new TextEncoder();
    type Connection = { account: string; url: string; controller: ReadableStreamDefaultController<Uint8Array>; aborted: boolean; closed: boolean; responseStatus: number; headers: Headers; resolve: (response: Response) => void };
    const connections: Connection[] = [];let nextStatus:number|null=null;
    const frame = (event: string, account: string, extra: Record<string,unknown> = {}, id?: string) => `${id === undefined ? '' : `id: ${id}\n`}event: ${event}\ndata: ${JSON.stringify({ schema_version: event === 'inbox.refresh' ? 'inbox-refresh-v1':'inbox-stream-v1',account_id:account,synthetic:true,...extra })}\n\n`;
    const active = () => { const value=connections.filter(item=>!item.aborted&&!item.closed).at(-1);if(!value)throw new Error('No active synthetic feed');return value; };
    window.fetch = async (input,init) => {
      const url=new URL(typeof input==='string'?input:input instanceof URL?input.href:input.url,window.location.href), matched=/^\/v1\/accounts\/([^/]+)\/inbox-stream$/.exec(url.pathname);
      if(!matched)return original(input,init);if(connections.length>=100)throw new Error('Synthetic feed bound');
      let controller!:ReadableStreamDefaultController<Uint8Array>;
      const stream=new ReadableStream<Uint8Array>({start(value){controller=value;},cancel(){connection.closed=true;}});
      let resolve!:(response:Response)=>void;const pending=new Promise<Response>(value=>{resolve=value;});
      const connection:Connection={account:matched[1],url:url.href,controller,aborted:false,closed:false,responseStatus:nextStatus??200,headers:new Headers(init?.headers),resolve};connections.push(connection);
      init?.signal?.addEventListener('abort',()=>{connection.aborted=true;if(!connection.closed){connection.closed=true;controller.error(new DOMException('Synthetic fetch aborted','AbortError'));}},{once:true});
      if(nextStatus!==null){const status=nextStatus;nextStatus=null;controller.close();connection.closed=true;resolve(new Response(null,{status}));}
      else {resolve(new Response(stream,{status:200,headers:{'Content-Type':'text/event-stream'}}));if(automaticReady)controller.enqueue(encoder.encode(frame('ready',connection.account,{connection_token:'synthetic-presence-lease-'+connections.length},`synthetic-cursor-${connections.length}`)));}
      return pending;
    };
    (window as unknown as { syntheticFeed: unknown }).syntheticFeed={
      snapshot:()=>connections.map(item=>({account:item.account,hasCursor:new URL(item.url).searchParams.has('cursor'),aborted:item.aborted,closed:item.closed,responseStatus:item.responseStatus,background:item.headers.get('X-MP-Background'),bootstrap:item.headers.get('X-MP-Bootstrap'),workspace:item.headers.get('X-Workspace-ID')})),
      ready:()=>{const item=active();item.controller.enqueue(encoder.encode(frame('ready',item.account,{connection_token:'synthetic-presence-lease-'+connections.length},`synthetic-cursor-${connections.length}`)));},
      refresh:(reload:string[],id='synthetic-next-cursor')=>{const item=active();item.controller.enqueue(encoder.encode(frame('inbox.refresh',item.account,{reload},id)));},
      control:(event:string)=>{const item=active();item.controller.enqueue(encoder.encode(frame(event,item.account)));},
      raw:(value:string)=>active().controller.enqueue(encoder.encode(value)),
      chunks:(values:number[][])=>{for(const value of values)active().controller.enqueue(new Uint8Array(value));},
      end:()=>{const item=active();item.controller.close();item.closed=true;},
      failNext:(status:number)=>{nextStatus=status;},
    };
  },{automaticReady});
}
type FeedControl = { snapshot:()=>{account:string;hasCursor:boolean;aborted:boolean;closed:boolean;responseStatus:number;background:string|null;bootstrap:string|null;workspace:string|null}[];ready:()=>void;refresh:(flags:string[],id?:string)=>void;control:(event:string)=>void;raw:(value:string)=>void;chunks:(values:number[][])=>void;end:()=>void };
export async function feedSnapshot(page: Page) {return page.evaluate(()=>(window as unknown as {syntheticFeed:FeedControl}).syntheticFeed.snapshot());}
export async function ready(page:Page) {await expect.poll(async()=>(await feedSnapshot(page)).some(item=>!item.aborted&&!item.closed)).toBe(true);await page.evaluate(()=>(window as unknown as {syntheticFeed:FeedControl}).syntheticFeed.ready());await expect(page.getByRole('status',{name:'Обновление inbox',exact:true})).toContainText('Обновления подключены');}
export async function emit(page:Page,flags:string[]) {await page.evaluate(flags=>(window as unknown as {syntheticFeed:FeedControl}).syntheticFeed.refresh(flags),flags);}
export async function control(page:Page,event:string) {await page.evaluate(event=>(window as unknown as {syntheticFeed:FeedControl}).syntheticFeed.control(event),event);}
export async function raw(page:Page,value:string) {await page.evaluate(value=>(window as unknown as {syntheticFeed:FeedControl}).syntheticFeed.raw(value),value);}
export const location=`/?workspace=${WORKSPACE}&account=${ACCOUNT}&view=inbox`;
