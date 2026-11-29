import { defineConfig, type Logger, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import { fileURLToPath, URL } from 'node:url';
import { execFileSync, spawn, type ChildProcess } from 'node:child_process';
import { existsSync, realpathSync } from 'node:fs';
import { shouldAutoFetchOcr } from './ocr-autofetch';

// One synchronous download of the floor-plan OCR model. Failure (offline, for
// example) only warns: the API still starts and floor-plan reads use the AI alone.
function fetchOcrModel(python: string, ml: string, logger: Logger): void {
  logger.info('[model-api] downloading the floor-plan OCR model once (ml/fetch_ocr.py)...');
  try {
    execFileSync(python, ['fetch_ocr.py'], {
      cwd: ml,
      timeout: 120_000,
      stdio: 'pipe',
      encoding: 'utf-8',
      env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
    });
    logger.info('[model-api] floor-plan OCR model ready');
  } catch (err) {
    const reason = String((err as Error).message).split('\n').find((line) => line.trim()) ?? 'unknown error';
    logger.warn(`[model-api] OCR model not downloaded (${reason}); floor-plan reads use the AI only. Run: python ml/fetch_ocr.py`);
  }
}

// `npm run dev` also starts the Flask model API (ml/api.py) on 127.0.0.1:3030,
// so the app never shows "ต่อกับ Model API ไม่ได้" just because it was not started.
// Uses ml/.venv when present, otherwise python on PATH (python3 outside Windows).
function modelApi(): Plugin {
  let proc: ChildProcess | undefined;
  return {
    name: 'model-api',
    apply: 'serve',
    configureServer(server) {
      // vitest builds a dev server too; a test run must not start (and hang on) the API.
      if (process.env.VITEST) return;
      const ml = fileURLToPath(new URL('./ml', import.meta.url));
      const isWindows = process.platform === 'win32';
      const venv = isWindows ? '.venv/Scripts/python.exe' : '.venv/bin/python';
      const fallback = isWindows ? 'python' : 'python3';
      const python = existsSync(`${ml}/${venv}`) ? `${ml}/${venv}` : fallback;
      if (!existsSync(`${ml}/models/ensemble.joblib`)) {
        server.config.logger.warn('[model-api] ml/models/ensemble.joblib missing - run ml/train_models.py first');
        return;
      }
      const ocrModel = `${ml}/models/ocr/OpenThai2.1-OCR-Text/det.onnx`;
      if (shouldAutoFetchOcr(process.env, existsSync(`${ml}/${venv}`), existsSync(ocrModel))) {
        fetchOcrModel(python, ml, server.config.logger);
      }
      proc = spawn(python, ['api.py'], {
        cwd: ml,
        stdio: 'inherit',
        env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
      });
      proc.on('exit', (code) => server.config.logger.warn(`[model-api] exited with code ${code}`));
      server.httpServer?.on('close', () => proc?.kill());
      process.on('exit', () => proc?.kill());
    },
  };
}

// https://vitejs.dev/config/
export default defineConfig({
  // The repo folder as the disk spells it. On Windows, building from a path whose
  // case differs (c:\users vs C:\Users) made Rollup bundle src/i18n.jsx and
  // react-router twice, so useLang() found no provider and the site rendered blank.
  root: realpathSync.native(fileURLToPath(new URL('.', import.meta.url))),
  plugins: [react(), modelApi()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks: {
          leaflet: ['leaflet'],
        },
      },
    },
  },
  server: {
    // IPv4 loopback explicitly: `tailscale serve` proxies to 127.0.0.1, and
    // Node's default "localhost" can bind ::1 only.
    host: '127.0.0.1',
    // Same-origin /api so the page works from any device that can reach the
    // dev server (Tailscale, LAN); the Flask API stays bound to localhost.
    proxy: {
      '/api': 'http://127.0.0.1:3030',
    },
  },
  // The Cloudflare tunnel forwards openplot.bkksmartstreet.com here; preview inherits server.proxy so /api works the same as in dev.
  preview: { host: '127.0.0.1', port: 4173, strictPort: true },
});
