// Runs one expression in the page of a WebView2 app that listens on a debugging port, and prints
// what it gives as JSON: node page.mjs <port> <expression>. try_update.py uses it.
const [port, expression] = process.argv.slice(2);
const pages = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
const page = pages.find((target) => target.type === "page");
if (!page) throw new Error("no page is open yet");
const socket = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.onopen = resolve;
  socket.onerror = () => reject(new Error("the page takes no connection"));
});
const answer = await new Promise((resolve) => {
  socket.onmessage = (event) => {
    const message = JSON.parse(event.data);
    if (message.id === 1) resolve(message);
  };
  // The app ends while it installs an update, and the answer never comes.
  socket.onclose = () => resolve({ result: { result: { value: "gone" } } });
  const params = { expression, awaitPromise: true, returnByValue: true };
  socket.send(JSON.stringify({ id: 1, method: "Runtime.evaluate", params }));
});
if (answer.error || answer.result.exceptionDetails) throw new Error(JSON.stringify(answer));
console.log(JSON.stringify(answer.result.result.value ?? null));
process.exit(0);
