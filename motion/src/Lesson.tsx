import React, {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {
	AbsoluteFill,
	Easing,
	Html5Audio,
	Img,
	cancelRender,
	continueRender,
	delayRender,
	interpolate,
	spring,
	staticFile,
	useCurrentFrame,
	useVideoConfig,
} from 'remotion';
import katex from 'katex';
import 'katex/dist/katex.min.css';
import {DrawnMark} from './marks';
import type {Beat, FrameItem, Item, LessonProps, MarkItem, MathItem, Scene, Style, TextItem} from './types';

// ------------------------------------------------------------------ theme
type Theme = {
	bg: string;
	ink: string;
	muted: string;
	accent: string;
	keyBg: string;
	wrong: string;
	right: string;
	mark: string;
	panel: string;
	headFont: string;
	bodyFont: string;
};

const THEMES: Record<Style, Theme> = {
	board: {
		// the black e-board of the original handwritten lessons
		bg: 'radial-gradient(ellipse at 50% 40%, #24272c 0%, #16181b 60%, #0c0d0f 100%)',
		ink: '#F4F0E4',
		muted: '#C3C8CF',
		accent: '#FFD54A',
		keyBg: 'rgba(255, 213, 74, 0.10)',
		wrong: '#FF9BA8',
		right: '#9BE8A9',
		mark: '#FFD54A',
		panel: '#060708',
		headFont: 'ABHand',
		bodyFont: 'ABHand',
	},
	slides: {
		bg: 'linear-gradient(180deg, #ffffff 0%, #f5f8fc 100%)',
		ink: '#1E293B',
		muted: '#64748B',
		accent: '#2563EB',
		keyBg: '#E8F0FE',
		wrong: '#DC2626',
		right: '#15803D',
		mark: '#F5B700',
		panel: '#0b1220',
		headFont: 'ABSans',
		bodyFont: 'ABSans',
	},
	cards: {
		bg: 'linear-gradient(160deg, #FFF8EE 0%, #FFEFD9 100%)',
		ink: '#2B2118',
		muted: '#7A6A58',
		accent: '#E8590C',
		keyBg: '#FFE3C4',
		wrong: '#C92A2A',
		right: '#2B8A3E',
		mark: '#F5B700',
		panel: '#2b2118',
		headFont: 'ABSans',
		bodyFont: 'ABSans',
	},
};

const W = 1920;
const MARGIN = 96;

// ------------------------------------------------------------------ helpers
const clamp = {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'} as const;

const useTime = () => {
	const frame = useCurrentFrame();
	const {fps} = useVideoConfig();
	return frame / fps;
};

const useSize = () => {
	const ref = useRef<HTMLDivElement>(null);
	const [size, setSize] = useState<[number, number]>([0, 0]);
	useLayoutEffect(() => {
		if (!ref.current) return;
		const w = ref.current.offsetWidth;
		const h = ref.current.offsetHeight;
		if (w !== size[0] || h !== size[1]) setSize([w, h]);
	});
	return [ref, size] as const;
};

const useFonts = (sans: string, hand: string) => {
	const [handle] = useState(() => delayRender('Loading fonts'));
	useEffect(() => {
		const faces = [
			new FontFace('ABSans', `url(${staticFile(sans)})`, {weight: '100 900'}),
			new FontFace('ABHand', `url(${staticFile(hand)})`),
		];
		Promise.all(faces.map((f) => f.load()))
			.then((loaded) => {
				loaded.forEach((f) => document.fonts.add(f));
				return document.fonts.ready;
			})
			.then(() => continueRender(handle))
			.catch((err) => cancelRender(err));
	}, [handle, sans, hand]);
};

const renderInline = (text: string): string => {
	// "$...$" segments become KaTeX; the rest is escaped text.
	const parts = text.split(/(\$[^$]+\$)/g);
	return parts
		.map((p) => {
			if (p.startsWith('$') && p.endsWith('$') && p.length > 2) {
				return katex.renderToString(p.slice(1, -1), {throwOnError: false});
			}
			return p.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
		})
		.join('');
};

const mmss = (sec: number) => `${String(Math.floor(sec / 60)).padStart(2, '0')}:${String(Math.floor(sec % 60)).padStart(2, '0')}`;

// ------------------------------------------------------------------ chrome
const Icon: React.FC<{kind: 'check' | 'cross' | 'pause' | 'play' | 'hand'; size: number; color: string}> = ({kind, size, color}) => {
	const sw = 2.6;
	const common = {width: size, height: size, viewBox: '0 0 24 24', fill: 'none', stroke: color, strokeWidth: sw, strokeLinecap: 'round' as const, strokeLinejoin: 'round' as const};
	if (kind === 'check') return <svg {...common}><path d="M5 12.5l4.2 4.2L19 7" /></svg>;
	if (kind === 'cross') return <svg {...common}><path d="M6 6l12 12M18 6L6 18" /></svg>;
	if (kind === 'pause') return <svg {...common} fill={color} stroke="none"><rect x="6" y="5" width="4" height="14" rx="1" /><rect x="14" y="5" width="4" height="14" rx="1" /></svg>;
	if (kind === 'play') return <svg {...common} fill={color} stroke="none"><path d="M8 5.5v13l11-6.5z" /></svg>;
	return <svg {...common}><path d="M12 3v10M8.5 6v8M15.5 5v8M5 10v5.5a6.5 6.5 0 0 0 13 0V9" /></svg>;
};

const Badge: React.FC<{text: string}> = ({text}) => (
	<div
		style={{
			position: 'absolute',
			top: 26,
			right: 30,
			padding: '10px 18px',
			borderRadius: 10,
			background: 'rgba(0,0,0,0.62)',
			color: '#fff',
			fontFamily: 'ABSans',
			fontWeight: 600,
			fontSize: 26,
			letterSpacing: 1,
			zIndex: 50,
		}}
	>
		{text}
	</div>
);

const CourseTitle: React.FC<{text: string; theme: Theme}> = ({text, theme}) => (
	<div
		style={{
			position: 'absolute',
			top: 36,
			left: MARGIN,
			maxWidth: 1180,
			color: theme.muted,
			fontFamily: 'ABSans',
			fontSize: 28,
			fontWeight: 500,
			whiteSpace: 'nowrap',
			overflow: 'hidden',
			textOverflow: 'ellipsis',
		}}
	>
		{text}
	</div>
);

const BoardTexture: React.FC = () => (
	<AbsoluteFill style={{opacity: 0.09, mixBlendMode: 'screen'}}>
		<svg width="100%" height="100%">
			<filter id="chalk">
				<feTurbulence type="fractalNoise" baseFrequency="0.8" numOctaves="3" seed="7" />
				<feColorMatrix type="saturate" values="0" />
			</filter>
			<rect width="100%" height="100%" filter="url(#chalk)" />
		</svg>
	</AbsoluteFill>
);

// ------------------------------------------------------------------ items
const reveal = (style: Style, t: number, appear: number, writeDur: number, fps: number, frame: number) => {
	const dt = t - appear;
	if (style === 'board') {
		const p = interpolate(dt, [0, Math.max(0.2, writeDur)], [0, 1], {...clamp});
		return {clipPath: `inset(-20% ${(1 - p) * 100}% -20% -2%)`, opacity: dt < 0 ? 0 : 1};
	}
	const s = spring({frame: frame - Math.round(appear * fps), fps, config: {damping: style === 'cards' ? 12 : 200, mass: 0.6}});
	if (style === 'cards') return {opacity: dt < 0 ? 0 : Math.min(1, s * 1.4), transform: `scale(${0.85 + 0.15 * s})`};
	return {opacity: dt < 0 ? 0 : s, transform: `translateY(${(1 - s) * 28}px)`};
};

const TextOrMath: React.FC<{
	item: TextItem | MathItem;
	marks: MarkItem[];
	theme: Theme;
	style: Style;
	t: number;
	fontSize: number;
}> = ({item, marks, theme, style, t, fontSize}) => {
	const frame = useCurrentFrame();
	const {fps} = useVideoConfig();
	const [ref, [w, h]] = useSize();
	if (t < item.appear) return <div style={{height: 0}} />;
	const role = ((item as {role?: string}).role ?? 'line') as TextItem['role'];
	const color =
		role === 'key' ? (style === 'board' ? theme.accent : theme.ink) : role === 'wrong' ? theme.wrong : role === 'right' ? theme.right : role === 'note' ? theme.muted : theme.ink;
	const size = role === 'note' ? fontSize * 0.78 : fontSize;
	const icon = role === 'wrong' ? 'cross' : role === 'right' ? 'check' : null;
	const isKeyBox = role === 'key' && style !== 'board';
	const anim = reveal(style, t, item.appear, item.writeDur, fps, frame);
	// a "wrong" line gets crossed out automatically 0.6 s after it is fully written
	const autoStrike = role === 'wrong' && t > item.appear + item.writeDur + 0.6;
	const isCard = style === 'cards' && role !== 'note';
	const cardBg = role === 'key' ? theme.keyBg : role === 'wrong' ? '#FFF1F1' : role === 'right' ? '#EEF8F0' : '#FFFFFF';
	const textStyle: React.CSSProperties = {
		color,
		fontFamily: style === 'board' ? 'ABHand' : 'ABSans',
		fontWeight: role === 'key' ? 700 : 500,
		fontSize: size,
		lineHeight: 1.32,
		padding: isKeyBox && !isCard ? '4px 18px' : '0 2px',
		borderRadius: 12,
		background: isKeyBox && !isCard ? theme.keyBg : 'transparent',
		fontStyle: role === 'note' ? 'italic' : 'normal',
	};
	// marker highlight that sweeps across a phrase at the moment it is spoken
	const hl = item.type === 'text' && !item.text.includes('$') ? item.hl ?? [] : [];
	let body: React.ReactNode;
	if (hl.length) {
		const chars = Array.from((item as TextItem).text);
		const parts: React.ReactNode[] = [];
		let i = 0;
		const sorted = [...hl].sort((a, b) => a[0] - b[0]);
		for (const [f, to, at] of sorted) {
			if (f > i) parts.push(<span key={`p${i}`}>{chars.slice(i, f).join('')}</span>);
			const p = interpolate(t, [at, at + 0.45], [0, 1], {...clamp, easing: Easing.out(Easing.cubic)});
			const mk = style === 'board' ? 'rgba(255, 213, 74, 0.38)' : 'rgba(255, 205, 40, 0.62)';
			parts.push(
				<span
					key={`h${f}`}
					style={{
						backgroundImage: `linear-gradient(${mk}, ${mk})`,
						backgroundRepeat: 'no-repeat',
						backgroundPosition: '0 88%',
						backgroundSize: `${p * 100}% ${style === 'board' ? 100 : 46}%`,
						borderRadius: 6,
					}}
				>
					{chars.slice(f, to).join('')}
				</span>,
			);
			i = Math.max(i, to);
		}
		if (i < chars.length) parts.push(<span key="tail">{chars.slice(i).join('')}</span>);
		body = <div style={textStyle}>{parts}</div>;
	} else {
		const html = item.type === 'math' ? katex.renderToString(item.tex, {throwOnError: false, displayMode: false}) : renderInline(item.text);
		body = <div style={textStyle} dangerouslySetInnerHTML={{__html: html}} />;
	}
	const iconEl = icon ? (
		<div
			style={{
				flex: 'none',
				width: size * 0.9,
				height: size * 0.9,
				borderRadius: '50%',
				border: `3px solid ${color}`,
				display: 'flex',
				alignItems: 'center',
				justifyContent: 'center',
			}}
		>
			<Icon kind={icon as 'check' | 'cross'} size={size * 0.62} color={color} />
		</div>
	) : null;
	const overlay =
		w > 0
			? [
					...marks.map((m) => (
						<DrawnMark
							key={m.id}
							shape={m.shape}
							w={m.shape === 'circle' ? w + 44 : m.shape === 'box' ? w + 24 : w}
							h={m.shape === 'circle' ? h + 30 : m.shape === 'box' ? h + 16 : h}
							seed={m.id}
							progressSec={t - m.appear}
							color={m.color ?? (m.shape === 'strike' ? theme.wrong : theme.mark)}
							strokeWidth={m.shape === 'strike' ? 6 : 5}
							style={{left: m.shape === 'circle' ? -22 : m.shape === 'box' ? -12 : 0, top: m.shape === 'circle' ? -15 : m.shape === 'box' ? -8 : 0}}
						/>
					)),
					autoStrike && !marks.some((m) => m.shape === 'strike') ? (
						<DrawnMark key="auto-strike" shape="strike" w={w} h={h} seed={`${item.id}-s`} progressSec={t - (item.appear + item.writeDur + 0.6)} color={theme.wrong} strokeWidth={6} style={{left: 0, top: 0}} />
					) : null,
			  ]
			: null;
	if (isCard) {
		return (
			<div style={{...anim, alignSelf: 'flex-start'}}>
				<div
					ref={ref}
					style={{
						position: 'relative',
						display: 'flex',
						alignItems: 'center',
						gap: 18,
						padding: '16px 30px',
						borderRadius: 22,
						background: cardBg,
						border: role === 'key' ? `3px solid ${theme.accent}` : '3px solid rgba(0,0,0,0.04)',
						boxShadow: '0 12px 28px rgba(120, 70, 20, 0.14)',
					}}
				>
					{iconEl}
					{body}
					{overlay}
				</div>
			</div>
		);
	}
	return (
		<div style={{display: 'flex', alignItems: 'center', gap: 18, ...anim}}>
			{iconEl}
			<div ref={ref} style={{position: 'relative', display: 'inline-block'}}>
				{body}
				{overlay}
			</div>
		</div>
	);
};

const FramePanel: React.FC<{item: FrameItem; marks: MarkItem[]; theme: Theme; t: number; w: number}> = ({item, marks, theme, t, w}) => {
	const h = Math.round(w / (item.aspect ?? 16 / 9));
	const dt = t - item.appear;
	const inP = interpolate(dt, [0, 0.45], [0, 1], {...clamp, easing: Easing.out(Easing.cubic)});
	// zoom into the crop region
	let s = 1 + 0.035 * interpolate(dt, [0, 8], [0, 1], clamp);
	let tx = -(s - 1) * w * 0.5;
	let ty = -(s - 1) * h * 0.5;
	if (item.crop) {
		const [cx0, cy0, cw, ch] = item.crop;
		const target = Math.min(2.6, Math.max(1, Math.min(1 / cw, 1 / ch) * 0.9));
		const z = interpolate(t, [item.zoomAt, item.zoomAt + 1.1], [0, 1], {...clamp, easing: Easing.inOut(Easing.cubic)});
		s = 1 + (target - 1) * z;
		const cx = (cx0 + cw / 2) * w;
		const cy = (cy0 + ch / 2) * h;
		tx = Math.min(0, Math.max(w - w * s, w / 2 - cx * s));
		ty = Math.min(0, Math.max(h - h * s, h / 2 - cy * s));
	}
	return (
		<div style={{width: w, opacity: inP, transform: `scale(${0.96 + 0.04 * inP})`}}>
		<div
			style={{
				position: 'relative',
				width: w,
				height: h,
				borderRadius: 18,
				overflow: 'hidden',
				background: theme.panel,
				boxShadow: '0 18px 40px rgba(0,0,0,0.35)',
			}}
		>
			<div style={{position: 'absolute', left: 0, top: 0, width: w, height: h, transformOrigin: '0 0', transform: `translate(${tx}px, ${ty}px) scale(${s})`}}>
				<Img src={staticFile(item.src)} style={{width: w, height: h, objectFit: 'cover'}} />
				{marks.map((m) => {
					const sw = 6 / s;
					if (m.shape === 'arrow' && m.from && m.to) {
						return (
							<DrawnMark key={m.id} shape="arrow" w={w} h={h} seed={m.id} progressSec={t - m.appear} color={m.color ?? theme.mark} strokeWidth={sw}
								from={[m.from[0] * w, m.from[1] * h]} to={[m.to[0] * w, m.to[1] * h]} style={{left: 0, top: 0}} />
						);
					}
					const b = m.box ?? [0.1, 0.1, 0.8, 0.8];
					const pad = m.shape === 'circle' ? 0.22 : 0.05;
					const bw = b[2] * w;
					const bh = b[3] * h;
					return (
						<DrawnMark key={m.id} shape={m.shape} w={bw * (1 + pad * 2)} h={bh * (1 + pad * 2)} seed={m.id} progressSec={t - m.appear}
							color={m.color ?? theme.mark} strokeWidth={sw} style={{left: b[0] * w - bw * pad, top: b[1] * h - bh * pad}} />
					);
				})}
			</div>
		</div>
			<div
				style={{
					marginTop: 14,
					display: 'inline-flex',
					alignItems: 'center',
					gap: 10,
					padding: '6px 16px',
					borderRadius: 8,
					background: 'rgba(0,0,0,0.62)',
					color: '#fff',
					fontFamily: 'ABSans',
					fontSize: 26,
					fontWeight: 600,
				}}
			>
				<Icon kind="play" size={22} color="#fff" />
				{item.caption}
			</div>
		</div>
	);
};

// ------------------------------------------------------------------ scene
const SceneView: React.FC<{scene: Scene; theme: Theme; style: Style; t: number; isLast: boolean; outroStart: number}> = ({scene, theme, style, t, isLast, outroStart}) => {
	const frame = useCurrentFrame();
	const {fps} = useVideoConfig();
	const end = isLast ? outroStart : scene.end;
	if (t < scene.start - 0.01 || t > end + 0.4) return null;
	const op = interpolate(t, [scene.start, scene.start + 0.35, end, end + 0.35], [0, 1, 1, 0], clamp);

	const frames = scene.items.filter((i): i is FrameItem => i.type === 'frame');
	const texts = scene.items.filter((i): i is TextItem | MathItem => i.type === 'text' || i.type === 'math');
	const marks = scene.items.filter((i): i is MarkItem => i.type === 'mark');
	const activeFrame = [...frames].reverse().find((f) => t >= f.appear) ?? null;
	const split = frames.length > 0;
	const n = texts.length;
	const base = split ? 50 : style === 'board' ? 68 : 62;
	const fontSize = n <= 3 ? base : n === 4 ? base * 0.92 : n === 5 ? base * 0.84 : base * 0.76;

	const hp = interpolate(t, [scene.start, scene.start + 0.7], [0, 1], {...clamp, easing: Easing.out(Easing.cubic)});
	const hs = spring({frame: frame - Math.round(scene.start * fps), fps, config: {damping: 14, mass: 0.7}});
	const headingAnim: React.CSSProperties =
		style === 'board'
			? {clipPath: `inset(-20% ${(1 - hp) * 100}% -20% -2%)`}
			: style === 'slides'
				? {opacity: hp, transform: `translateX(${(1 - hp) * -40}px)`}
				: {opacity: Math.min(1, hs * 1.3), transform: `scale(${0.9 + 0.1 * hs})`};

	const textColumn = (
		<div style={{display: 'flex', flexDirection: 'column', gap: split ? 22 : 30}}>
			{texts.map((it) => (
				<TextOrMath key={it.id} item={it} marks={marks.filter((m) => m.target === it.id)} theme={theme} style={style} t={t} fontSize={fontSize} />
			))}
		</div>
	);

	return (
		<AbsoluteFill style={{opacity: op}}>
			<div
				style={{
					position: 'absolute',
					left: MARGIN,
					top: 108,
					right: 520,
					color: style === 'board' ? theme.ink : theme.accent,
					fontFamily: style === 'board' ? 'ABHand' : 'ABSans',
					fontWeight: 800,
					fontSize: 66,
					lineHeight: 1.15,
					...headingAnim,
				}}
			>
				{scene.heading}
			</div>
			{style === 'board' ? (
				<div style={{position: 'absolute', left: MARGIN, top: 196, width: 220 * hp, height: 4, borderRadius: 2, background: theme.accent, opacity: 0.85}} />
			) : null}
			{split ? (
				<div style={{position: 'absolute', left: MARGIN, top: 250, right: MARGIN, bottom: 200, display: 'flex', gap: 56, alignItems: 'flex-start'}}>
					<div style={{flex: 'none', width: 1000}}>
						{activeFrame ? (
							<FramePanel item={activeFrame} marks={marks.filter((m) => m.target === activeFrame.id)} theme={theme} t={t} w={Math.round(Math.min(1000, 562 * (activeFrame.aspect ?? 16 / 9)))} />
						) : (
							<div style={{width: 1000, height: 562}} />
						)}
					</div>
					<div style={{flex: 1, paddingTop: 6}}>{textColumn}</div>
				</div>
			) : (
				<div style={{position: 'absolute', left: MARGIN + 24, top: 262, right: MARGIN, bottom: 200, display: 'flex', justifyContent: style === 'board' ? 'flex-start' : 'center'}}>
					<div style={{minWidth: style === 'board' ? 0 : 1100}}>{textColumn}</div>
				</div>
			)}
		</AbsoluteFill>
	);
};

// ------------------------------------------------------------------ subtitles (karaoke)
const Subtitles: React.FC<{beats: Beat[]; t: number}> = ({beats, t}) => {
	const beat = beats.find((b) => t >= b.start - 0.05 && t < b.end + 0.05);
	if (!beat || t > beat.speechEnd + 0.6) return null;
	let ci = 0;
	beat.chunks.forEach(([a], i) => {
		if (beat.chars[a] !== undefined && t >= beat.chars[a] - 0.08) ci = i;
	});
	const [a, b] = beat.chunks[ci] ?? [0, beat.say.length];
	const chars = Array.from(beat.say).slice(a, b);
	const inEmph = (i: number) => beat.emph.some(([f, to]) => i >= f && i < to);
	return (
		<div
			style={{
				position: 'absolute',
				left: 0,
				right: 0,
				bottom: 46,
				display: 'flex',
				justifyContent: 'center',
				zIndex: 40,
			}}
		>
			<div
				style={{
					maxWidth: 1600,
					padding: '14px 34px',
					borderRadius: 16,
					background: 'rgba(10, 14, 20, 0.72)',
					fontFamily: 'ABSans',
					fontWeight: 600,
					fontSize: 46,
					lineHeight: 1.35,
					letterSpacing: 1,
					textAlign: 'center',
				}}
			>
				{chars.map((ch, k) => {
					const i = a + k;
					const spoken = t >= (beat.chars[i] ?? 0) - 0.03;
					const emph = inEmph(i);
					const pop = emph && spoken ? interpolate(t - beat.chars[i], [0, 0.12, 0.3], [1, 1.18, 1.08], clamp) : 1;
					return (
						<span
							key={i}
							style={{
								color: emph && spoken ? '#FFD54A' : '#FFFFFF',
								opacity: spoken ? 1 : 0.42,
								display: 'inline-block',
								transform: `scale(${pop})`,
							}}
						>
							{ch}
						</span>
					);
				})}
			</div>
		</div>
	);
};

const ThinkTimer: React.FC<{beats: Beat[]; t: number; theme: Theme}> = ({beats, t, theme}) => {
	const b = beats.find((x) => x.think && t >= x.think[0] && t < x.think[1]);
	if (!b || !b.think) return null;
	const [s, e] = b.think;
	const p = (t - s) / (e - s);
	const left = Math.ceil(e - t);
	const r = 110;
	const c = 2 * Math.PI * r;
	const op = interpolate(t, [s, s + 0.25, e - 0.2, e], [0, 1, 1, 0], clamp);
	return (
		<div style={{position: 'absolute', right: 150, bottom: 240, width: 300, height: 300, opacity: op, zIndex: 45, display: 'flex', alignItems: 'center', justifyContent: 'center', transform: `scale(${0.9 + 0.1 * op})`}}>
			<svg width={300} height={300} style={{position: 'absolute'}}>
				<circle cx={150} cy={150} r={r} fill="rgba(0,0,0,0.62)" stroke="rgba(255,255,255,0.25)" strokeWidth={14} />
				<circle cx={150} cy={150} r={r} fill="none" stroke={theme.mark} strokeWidth={14} strokeLinecap="round" strokeDasharray={c} strokeDashoffset={c * p} transform="rotate(-90 150 150)" />
			</svg>
			<div style={{position: 'relative', zIndex: 1, textAlign: 'center', color: '#fff', fontFamily: 'ABSans', fontWeight: 800}}>
				<div style={{fontSize: 38}}>想一想</div>
				<div style={{fontSize: 76, lineHeight: 1}}>{left}</div>
			</div>
		</div>
	);
};

// ------------------------------------------------------------------ intro / outro
const Intro: React.FC<{props: LessonProps; t: number; theme: Theme}> = ({props, t, theme}) => {
	if (t > props.introEnd + 0.4) return null;
	const op = interpolate(t, [props.introEnd - 0.1, props.introEnd + 0.35], [1, 0], clamp);
	const zoom = interpolate(t, [0, props.introEnd], [1.0, 1.07], clamp);
	const qChars = Array.from(props.question);
	const typed = Math.round(interpolate(t, [0.45, Math.min(props.introEnd - 0.7, 0.45 + qChars.length * 0.035)], [0, qChars.length], clamp));
	const chipIn = interpolate(t, [0.1, 0.5], [0, 1], clamp);
	const bubbleIn = interpolate(t, [0.3, 0.65], [0, 1], {...clamp, easing: Easing.out(Easing.back(1.6))});
	return (
		<AbsoluteFill style={{opacity: op, background: theme.panel}}>
			{props.tFrame ? <Img src={staticFile(props.tFrame)} style={{width: '100%', height: '100%', objectFit: 'cover', transform: `scale(${zoom})`, filter: 'blur(2px) brightness(0.45)'}} /> : null}
			<div style={{position: 'absolute', left: MARGIN, top: 150, opacity: chipIn, padding: '10px 22px', borderRadius: 999, background: theme.mark, color: '#1b1b1b', fontFamily: 'ABSans', fontWeight: 800, fontSize: 34}}>
				<span style={{display: 'inline-flex', alignItems: 'center', gap: 12}}><Icon kind="pause" size={34} color="#1b1b1b" />原片 {props.tLabel}　學生在這裡卡住了</span>
			</div>
			<div
				style={{
					position: 'absolute',
					left: MARGIN,
					right: 260,
					top: 290,
					padding: '36px 46px',
					borderRadius: 28,
					background: 'rgba(255,255,255,0.96)',
					color: '#1f2937',
					fontFamily: 'ABSans',
					fontWeight: 600,
					fontSize: 50,
					lineHeight: 1.45,
					transform: `scale(${0.9 + 0.1 * bubbleIn})`,
					transformOrigin: '10% 100%',
					opacity: bubbleIn,
					boxShadow: '0 20px 50px rgba(0,0,0,0.4)',
				}}
			>
				<div style={{fontSize: 30, color: '#6b7280', marginBottom: 10, fontWeight: 700, display: 'flex', alignItems: 'center', gap: 10}}><Icon kind="hand" size={32} color="#6b7280" />學生的問題</div>
				{qChars.slice(0, typed).join('')}
				<span style={{opacity: typed < qChars.length ? 1 : 0}}>▍</span>
			</div>
		</AbsoluteFill>
	);
};

const Outro: React.FC<{props: LessonProps; t: number; theme: Theme}> = ({props, t, theme}) => {
	if (t < props.outroStart) return null;
	const op = interpolate(t, [props.outroStart, props.outroStart + 0.4], [0, 1], clamp);
	const zoom = interpolate(t, [props.outroStart, props.durationSec], [1.12, 1.0], {...clamp, easing: Easing.out(Easing.cubic)});
	const pulse = 1 + 0.06 * Math.sin((t - props.outroStart) * 6);
	return (
		<AbsoluteFill style={{opacity: op, background: theme.panel}}>
			{props.tFrame ? <Img src={staticFile(props.tFrame)} style={{width: '100%', height: '100%', objectFit: 'cover', transform: `scale(${zoom})`, filter: 'brightness(0.62)'}} /> : null}
			<div style={{position: 'absolute', left: 0, right: 0, top: 420, display: 'flex', justifyContent: 'center'}}>
				<div style={{display: 'flex', alignItems: 'center', gap: 28, padding: '28px 48px', borderRadius: 24, background: 'rgba(0,0,0,0.7)', color: '#fff', fontFamily: 'ABSans', fontWeight: 800, fontSize: 56}}>
					<div style={{width: 92, height: 92, borderRadius: '50%', background: theme.mark, color: '#1b1b1b', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 50, transform: `scale(${pulse})`}}><Icon kind="play" size={52} color="#1b1b1b" /></div>
					回到原片 {props.tLabel}，繼續看
				</div>
			</div>
		</AbsoluteFill>
	);
};

// ------------------------------------------------------------------ root
const KatexWarmup: React.FC = () => (
	<div style={{position: 'absolute', opacity: 0, pointerEvents: 'none'}} dangerouslySetInnerHTML={{__html: katex.renderToString('x^2+\\sqrt{y}=\\frac{a}{b}\\times 3', {throwOnError: false})}} />
);

export const Lesson: React.FC<LessonProps> = (props) => {
	useFonts(props.fonts.sans, props.fonts.hand);
	const t = useTime();
	const theme = THEMES[props.style] ?? THEMES.board;
	const beats = props.scenes.flatMap((s) => s.beats);
	return (
		<AbsoluteFill style={{background: theme.bg, width: W}}>
			<KatexWarmup />
			{props.style === 'board' ? <BoardTexture /> : null}
			<CourseTitle text={props.title} theme={theme} />
			{props.scenes.map((s, i) => (
				<SceneView key={s.id} scene={s} theme={theme} style={props.style} t={t} isLast={i === props.scenes.length - 1} outroStart={props.outroStart} />
			))}
			<ThinkTimer beats={beats} t={t} theme={theme} />
			<Subtitles beats={beats} t={t} />
			<Intro props={props} t={t} theme={theme} />
			<Outro props={props} t={t} theme={theme} />
			<Badge text={props.badge} />
			{props.audio ? <Html5Audio src={staticFile(props.audio)} /> : null}
		</AbsoluteFill>
	);
};
