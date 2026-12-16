import { writeSync } from "node:fs";
import { openHost } from "./host.mjs";

const [binary, channel] = process.argv.slice(2);
const { shutdown, transport } = await openHost(binary);
await shutdown.shutdown(0);
transport.check();
writeSync(Number(channel), "HOST_READY\n");
