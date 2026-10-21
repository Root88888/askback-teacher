// Render a few still frames of the lesson (bundle once, many frames): a fast preview.
//   node stills.mjs <props.json> <publicDir> <outDir> <sec> [<sec> ...]
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {bundle} from '@remotion/bundler';
import {renderStill, selectComposition} from '@remotion/renderer';

const here = path.dirname(fileURLToPath(import.meta.url));
const [propsPath, publicDir, outDir, ...secs] = process.argv.slice(2);
const inputProps = JSON.parse(fs.readFileSync(propsPath, 'utf-8'));
fs.mkdirSync(outDir, {recursive: true});
const serveUrl = await bundle({entryPoint: path.join(here, 'src', 'index.ts'), publicDir});
const composition = await selectComposition({serveUrl, id: 'Lesson', inputProps});
for (const s of secs) {
	const sec = Number(s);
	const frame = Math.max(0, Math.min(composition.durationInFrames - 1, Math.round(sec * composition.fps)));
	const output = path.join(outDir, `preview_${sec.toFixed(1).padStart(5, '0')}s.png`);
	await renderStill({composition, serveUrl, output, frame, inputProps});
	console.log(output);
}
