import { MatchStage as PlaymatMatchStage, type MatchStageProps } from '@playmat/app/match/MatchStage';
import { handsByPlayer } from './source.mjs';

/** Supply the evaluator's archived hands to the native board without a seat selector. */
export function MatchStage(props: MatchStageProps) {
  return <PlaymatMatchStage {...props} reviewLayout replayHands={handsByPlayer(props.state.view)} />;
}
