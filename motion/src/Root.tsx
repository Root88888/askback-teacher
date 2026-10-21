import React from 'react';
import {Composition} from 'remotion';
import {Lesson} from './Lesson';
import {defaultProps, LessonProps} from './types';

export const RemotionRoot: React.FC = () => {
	return (
		<Composition
			id="Lesson"
			component={Lesson}
			defaultProps={defaultProps}
			width={1920}
			height={1080}
			fps={30}
			durationInFrames={360}
			calculateMetadata={({props}: {props: LessonProps}) => ({
				durationInFrames: Math.max(1, Math.round(props.durationSec * props.fps)),
				fps: props.fps,
				width: props.width,
				height: props.height,
			})}
		/>
	);
};
