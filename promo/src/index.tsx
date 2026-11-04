import { Composition, registerRoot } from "remotion";
import { Film } from "./Film";

const Root = () => (
  <Composition
    id="FrogLaunch"
    component={Film}
    width={1920}
    height={1080}
    fps={30}
    durationInFrames={1800}
    defaultProps={{ voice: true, music: true, sfx: true }}
  />
);
registerRoot(Root);
