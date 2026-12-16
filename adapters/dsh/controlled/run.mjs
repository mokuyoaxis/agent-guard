import { openHost } from "./host.mjs";

const [binary, baseUrl, task, descriptor] = process.argv.slice(2);
await openHost(binary, { baseUrl, task, channel: Number(descriptor) });
