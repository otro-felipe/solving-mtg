import { execFileSync } from 'node:child_process';
import { existsSync, symlinkSync } from 'node:fs';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = fileURLToPath(new URL('.', import.meta.url));
const pinnedClient = join(root, '..', '.build', 'playmat-replay-client', 'Mage.Web.Client');
const defaultClient = existsSync(pinnedClient) ? pinnedClient : join(homedir(), 'Desktop/mtg-trainer/playmat/Mage.Web.Client');
const client = resolve(process.env.PLAYMAT_REPLAY_CLIENT ?? defaultClient);
const revision = '4f05857d4e2fcb73baab2acab888f1e1885e6b80';
const current = execFileSync('git', ['-C', client, 'rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();
if (current !== revision) throw new Error(`El replay nativo requiere Playmat ${revision}; el checkout está en ${current}.`);

function port(variable, fallback) {
  const value = Number(process.env[variable] ?? fallback);
  if (!Number.isInteger(value) || value < 1 || value > 65_535) throw new Error(`Puerto inválido para ${variable}.`);
  return value;
}

const nativePort = port('PLAYMAT_REPLAY_PORT', 8767);
const viewerPort = port('PLAYMAT_VIEWER_PORT', 8766);
const clientModules = join(client, 'node_modules');
const modules = join(root, 'node_modules');
if (!existsSync(clientModules)) throw new Error('Faltan las dependencias instaladas del cliente de Playmat.');
if (!existsSync(modules)) symlinkSync(clientModules, modules, 'dir');

const requireClient = createRequire(join(client, 'package.json'));
const { createServer } = await import(pathToFileURL(requireClient.resolve('vite')).href);
const nativeReplayScreen = join(client, 'src', 'app', 'replay', 'ReplayScreen.tsx');
const server = await createServer({
  root,
  configFile: false,
  envDir: false,
  cacheDir: join(root, '.vite-cache'),
  publicDir: join(client, 'public'),
  esbuild: { jsx: 'automatic' },
  define: {
    'import.meta.env.VITE_PRIVATE_PLAYTESTING': '"false"',
    'import.meta.env.VITE_MAGE_SERVER_URL': '"ws://127.0.0.1:1"',
  },
  resolve: { alias: { '@playmat': join(client, 'src') }, dedupe: ['react', 'react-dom'] },
  plugins: [{
    name: 'solving-mtg-evaluator-hands',
    enforce: 'pre',
    resolveId(id, importer) {
      if (id === '../match/MatchStage' && importer?.split('?')[0] === nativeReplayScreen) {
        return join(root, 'EvaluatorMatchStage.tsx');
      }
    },
  }],
  server: {
    host: '127.0.0.1',
    port: nativePort,
    strictPort: true,
    hmr: false,
    fs: { allow: [root, join(client, 'src'), join(client, 'public'), clientModules] },
    proxy: {
      '^/api/(games|tournament|native-replay(?:/export)?)(\\?|$)': { target: `http://127.0.0.1:${viewerPort}`, changeOrigin: true },
    },
  },
});

await server.listen();
console.log(`Replay nativo de Playmat en http://127.0.0.1:${nativePort}/`);
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.once(signal, async () => { await server.close(); process.exit(0); });
}
