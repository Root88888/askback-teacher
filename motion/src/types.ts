// Timeline produced by scripts/render.py. All times are absolute seconds in the final video.

export type Style = 'board' | 'slides' | 'cards';
export type Box = [number, number, number, number]; // x, y, w, h normalised 0..1
export type Pt = [number, number];

export type TextItem = {
	id: string;
	type: 'text';
	appear: number;
	text: string;
	role: 'line' | 'key' | 'wrong' | 'right' | 'note';
	writeDur: number;
	hl?: Array<[number, number, number]>; // [from, to, time]: marker-highlight these chars when spoken
};

export type MathItem = {
	id: string;
	type: 'math';
	appear: number;
	tex: string;
	writeDur: number;
};

export type FrameItem = {
	id: string;
	type: 'frame';
	appear: number;
	src: string;
	caption: string;
	crop: Box | null;
	zoomAt: number;
	aspect?: number; // width / height of the source frame
};

export type MarkItem = {
	id: string;
	type: 'mark';
	appear: number;
	shape: 'circle' | 'box' | 'underline' | 'arrow' | 'strike';
	target: string; // id of a text/math/frame item
	box: Box | null; // region on a frame (normalised); null = whole text item
	from: Pt | null; // arrow on a frame
	to: Pt | null;
	color: string | null;
};

export type Item = TextItem | MathItem | FrameItem | MarkItem;

export type Beat = {
	id: string;
	start: number;
	speechEnd: number;
	end: number;
	say: string;
	chars: number[]; // absolute time each character of `say` is spoken
	emph: Array<[number, number]>; // [from, to) char ranges to highlight when spoken
	chunks: Array<[number, number]>; // subtitle chunks [from, to)
	think: [number, number] | null; // silent "think" window after speech
};

export type Scene = {
	id: string;
	heading: string;
	start: number;
	end: number;
	items: Item[];
	beats: Beat[];
};

export type LessonProps = {
	fps: number;
	width: number;
	height: number;
	durationSec: number;
	style: Style;
	title: string;
	badge: string;
	question: string;
	tLabel: string;
	audio: string | null;
	introEnd: number;
	outroStart: number;
	tFrame: string | null;
	fonts: {sans: string; hand: string};
	scenes: Scene[];
};

export const defaultProps: LessonProps = {
	fps: 30,
	width: 1920,
	height: 1080,
	durationSec: 12,
	style: 'board',
	title: '示範',
	badge: 'AI 生成教學示範，非原講者本人',
	question: '為什麼這樣算不對？',
	tLabel: '00:00',
	audio: null,
	introEnd: 3,
	outroStart: 10,
	tFrame: null,
	fonts: {sans: 'fonts/NotoSansTC-VF.ttf', hand: 'fonts/LXGWWenKaiTC-Medium.ttf'},
	scenes: [],
};
