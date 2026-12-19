import core from "./ja.json";
import { stressJa } from "./stress";
import { deskJa } from "./desk";
import bots from "./bots.json";
import { workshopJa } from "./workshop";

export default { ...core, ...stressJa, ...deskJa, ...bots, ...workshopJa };
