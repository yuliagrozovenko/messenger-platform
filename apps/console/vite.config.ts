import { createLogger, defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
const logger = createLogger();
const logError = logger.error.bind(logger);
logger.error = (message, options) => {
  const lineEnd = message.indexOf('\n');
  const firstLine = lineEnd < 0 ? message : message.slice(0, lineEnd);
  // Vite colors the URL; retain its closing ANSI sequence and the error stack.
  const safeLine = firstLine.replace(
    /((?:http|ws) proxy error: [^\r\n?\x1b]*)\?[^\r\n\x1b]*/,
    '$1?[redacted]'
  );
  logError(safeLine + (lineEnd < 0 ? '' : message.slice(lineEnd)), options);
};
const feedTarget = process.env.MP_LOCAL_INBOX_FEED_TARGET ?? 'http://127.0.0.1:8000';
const target = new URL(feedTarget);
if (target.protocol !== 'http:' || !['127.0.0.1','localhost'].includes(target.hostname) || target.username || target.password || target.search || target.hash || target.pathname !== '/' || !target.port || Number(target.port) < 1 || Number(target.port) > 65535) throw new Error('Invalid local inbox feed target');
export default defineConfig({
  customLogger: logger,
  plugins: [react()],
  build: {
    rolldownOptions: {
      output: {
        codeSplitting: { groups: [{ name: 'vendor', test: /[/\\]node_modules[/\\]/ }] },
      },
    },
  },
  server: {
    port: 5173, strictPort: true,
    proxy: {
      '^/v1/accounts/[^/]+/inbox-stream(?:\\?|$)': {
        target: feedTarget, changeOrigin: true,
        configure(proxy) {
          proxy.on('proxyRes', (upstream, _request, downstream) => {
            let ended = false;
            const stop = () => {
              if (!downstream.writableEnded && !downstream.destroyed) downstream.destroy();
            };
            const onEnd = () => { ended = true; };
            const onClose = () => {
              if (!ended && !upstream.complete) stop();
              upstream.off('end', onEnd);
              upstream.off('aborted', stop);
              upstream.off('error', stop);
              upstream.off('close', onClose);
            };
            upstream.once('end', onEnd);
            upstream.once('aborted', stop);
            // aborted can precede ECONNRESET. Keep its handler until close so
            // destroying the downstream cannot leave an unhandled error.
            upstream.on('error', stop);
            upstream.once('close', onClose);
          });
        }
      },
      '/v1': 'http://127.0.0.1:8000', '/health': 'http://127.0.0.1:8000'
    }
  }
});
