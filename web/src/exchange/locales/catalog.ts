import core from "./ja.json";
import { stressJa } from "./stress";
import { deskJa } from "./desk";
import bots from "./bots.json";
import { workshopJa } from "./workshop";
import { researchJa } from "./research";
import { dataJa } from "./data";
import { accountingJa } from "./accounting";
import { advancedJa } from "./advanced";

export default { ...core, ...stressJa, ...deskJa, ...bots, ...workshopJa, ...dataJa, ...researchJa, ...accountingJa, ...advancedJa };
