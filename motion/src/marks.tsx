// Hand-drawn style annotations (circle / box / underline / strike / arrow) that
// "draw themselves" via stroke-dash animation. Deterministic jitter per id.
import React from 'react';
import {interpolate, Easing, random} from 'remotion';

type Shape = 'circle' | 'box' | 'underline' | 'arrow' | 'strike';

const jitter = (seed: string, i: number, amp: number) => (random(`${seed}-${i}`) - 0.5) * 2 * amp;

const pathFrom = (pts: Array<[number, number]>) =>
	pts.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(2)} ${p[1].toFixed(2)}`).join(' ');

// All paths are in a w x h user space (pixels of the overlay).
export const markPath = (shape: Shape, w: number, h: number, seed: string, from?: [number, number], to?: [number, number]): string => {
	if (shape === 'circle') {
		const cx = w / 2;
		const cy = h / 2;
		const rx = w / 2;
		const ry = h / 2;
		const pts: Array<[number, number]> = [];
		const n = 72;
		const startA = -Math.PI * 0.62;
		for (let i = 0; i <= n; i++) {
			const a = startA + (i / n) * Math.PI * 2.18; // overshoot like a real hand
			const k = 1 + jitter(seed, i, 0.025) + (i / n) * 0.05;
			pts.push([cx + Math.cos(a) * rx * k, cy + Math.sin(a) * ry * k]);
		}
		return pathFrom(pts);
	}
	if (shape === 'box') {
		const j = (i: number) => jitter(seed, i, Math.min(w, h) * 0.03);
		const pts: Array<[number, number]> = [
			[j(1), j(2)],
			[w + j(3), j(4)],
			[w + j(5), h + j(6)],
			[j(7), h + j(8)],
			[j(9) + 2, j(10) - 4],
		];
		return pathFrom(pts);
	}
	if (shape === 'underline') {
		const pts: Array<[number, number]> = [];
		for (let i = 0; i <= 24; i++) {
			const x = (i / 24) * w;
			pts.push([x, h - 2 + Math.sin(i * 0.9) * 2.5 + jitter(seed, i, 1.2)]);
		}
		return pathFrom(pts);
	}
	if (shape === 'strike') {
		return pathFrom([
			[-6, h * 0.58 + jitter(seed, 1, 3)],
			[w * 0.5, h * 0.5 + jitter(seed, 2, 3)],
			[w + 6, h * 0.42 + jitter(seed, 3, 3)],
		]);
	}
	// arrow from -> to (pixels)
	const f = from ?? [0, h];
	const t = to ?? [w, 0];
	const dx = t[0] - f[0];
	const dy = t[1] - f[1];
	const len = Math.hypot(dx, dy) || 1;
	const ux = dx / len;
	const uy = dy / len;
	const head = Math.min(36, len * 0.3);
	const left: [number, number] = [t[0] - ux * head - uy * head * 0.55, t[1] - uy * head + ux * head * 0.55];
	const right: [number, number] = [t[0] - ux * head + uy * head * 0.55, t[1] - uy * head - ux * head * 0.55];
	const mid: [number, number] = [(f[0] + t[0]) / 2 - uy * len * 0.06, (f[1] + t[1]) / 2 + ux * len * 0.06];
	const curve: Array<[number, number]> = [];
	for (let i = 0; i <= 20; i++) {
		const s = i / 20;
		curve.push([
			(1 - s) * (1 - s) * f[0] + 2 * (1 - s) * s * mid[0] + s * s * t[0],
			(1 - s) * (1 - s) * f[1] + 2 * (1 - s) * s * mid[1] + s * s * t[1],
		]);
	}
	return `${pathFrom(curve)} M${left[0]} ${left[1]} L${t[0]} ${t[1]} L${right[0]} ${right[1]}`;
};

export const DrawnMark: React.FC<{
	shape: Shape;
	w: number;
	h: number;
	seed: string;
	progressSec: number; // seconds since the mark appeared (negative = not yet)
	color: string;
	strokeWidth: number;
	from?: [number, number];
	to?: [number, number];
	style?: React.CSSProperties;
}> = ({shape, w, h, seed, progressSec, color, strokeWidth, from, to, style}) => {
	if (progressSec < 0) return null;
	const dur = shape === 'circle' ? 0.7 : shape === 'arrow' ? 0.6 : 0.45;
	const p = interpolate(progressSec, [0, dur], [0, 1], {
		extrapolateLeft: 'clamp',
		extrapolateRight: 'clamp',
		easing: Easing.out(Easing.cubic),
	});
	const d = markPath(shape, w, h, seed, from, to);
	return (
		<svg
			width={w}
			height={h}
			viewBox={`0 0 ${w} ${h}`}
			style={{position: 'absolute', overflow: 'visible', pointerEvents: 'none', ...style}}
		>
			<path
				d={d}
				fill="none"
				stroke={color}
				strokeWidth={strokeWidth}
				strokeLinecap="round"
				strokeLinejoin="round"
				pathLength={1}
				strokeDasharray={1}
				strokeDashoffset={1 - p}
				style={{filter: 'drop-shadow(0 2px 3px rgba(0,0,0,0.25))'}}
			/>
		</svg>
	);
};
