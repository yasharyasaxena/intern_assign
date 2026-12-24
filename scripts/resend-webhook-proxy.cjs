"use strict";

const http = require("node:http");

const route = "/api/v1/webhooks/resend";
const host = "127.0.0.1";
const backendPort = Number(process.argv[2] ?? 8000);
const proxyPort = 8123;

if (!Number.isInteger(backendPort) || backendPort < 1 || backendPort > 65535) {
  throw new Error("Pass a valid local backend port as the first argument.");
}

http.createServer((incoming, outgoing) => {
  if (incoming.method !== "POST" || incoming.url !== route) {
    outgoing.writeHead(404).end();
    return;
  }
  const upstream = http.request({
    hostname: host,
    port: backendPort,
    path: route,
    method: "POST",
    headers: { ...incoming.headers, host: host + ":" + backendPort },
  }, (reply) => {
    outgoing.writeHead(reply.statusCode, reply.headers);
    reply.on("error", () => outgoing.destroy());
    reply.pipe(outgoing);
  });
  upstream.setTimeout(15000, () => upstream.destroy());
  upstream.on("error", () => {
    if (outgoing.headersSent) outgoing.destroy();
    else outgoing.writeHead(502).end();
  });
  outgoing.on("close", () => {
    if (!outgoing.writableEnded) upstream.destroy();
  });
  incoming.pipe(upstream);
}).listen(proxyPort, host, () => {
  console.log("Resend webhook proxy listening on http://" + host + ":" + proxyPort);
});
