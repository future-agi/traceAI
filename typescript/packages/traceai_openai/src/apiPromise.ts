// Use the SDK's lazy transformation, not Promise.then(): SDK helpers call
// _thenUnwrap themselves, and asResponse must never start parsing the body.
// Structural detection also works across SDK versions and duplicate installs.
interface SDKPromise<T> extends Promise<T> {
  _thenUnwrap<U>(transform: (data: T) => U): SDKPromise<U>;
  asResponse(): Promise<{ status: number }>;
  withResponse(): Promise<{ data: T }>;
}

function isSDKPromise<T>(promise: Promise<T>): promise is SDKPromise<T> {
  const candidate = promise as Partial<SDKPromise<T>>;
  return typeof candidate._thenUnwrap === "function" &&
    typeof candidate.asResponse === "function" &&
    typeof candidate.withResponse === "function";
}

let warnedUnusedFailure = false;

/** Names the kind of error only: provider messages can contain request content. */
function warnUnusedFailure(error: unknown): void {
  if (warnedUnusedFailure) return;
  warnedUnusedFailure = true;
  const { constructor, status } = (error ?? {}) as { constructor?: { name?: string }; status?: unknown };
  try {
    console.warn(
      `[@traceai/openai] An OpenAI request failed (${constructor?.name ?? "Error"}${typeof status === "number" ? `, status ${status}` : ""}) ` +
      "and nothing in the program was waiting for it. Await the request or add .catch(): " +
      "without tracing, Node.js ends the program for this. Further cases are not reported.",
    );
  } catch { /* The host may replace console. */ }
}

export function observeAPIPromise<T>(
  promise: Promise<T>,
  onResult: (value: T) => T,
  onError: (error: unknown) => void,
  onRawResponse: (response: { status: number }) => void,
): Promise<T> {
  const reject = (error: unknown): never => {
    onError(error);
    throw error;
  };
  if (!isSDKPromise(promise)) {
    // Preserve compatibility with clients/test doubles returning plain promises.
    return promise.then(onResult).catch(reject);
  }

  const observed = promise._thenUnwrap(onResult);
  let used = false;
  // SDK 4–7 keep the transport promise separate from lazy body parsing. Replace
  // it only on our derived APIPromise, so that every native consumer/helper gets
  // this same rejection.
  const transport = observed as SDKPromise<T> & { responsePromise?: Promise<unknown> };
  if (
    transport.responsePromise &&
    !Object.prototype.hasOwnProperty.call(observed, "asResponse")
  ) {
    transport.responsePromise = transport.responsePromise.catch(reject);
  }
  // A failed request that the program never used does not end the program; it is
  // reported once. A consumer has its own promise, so its error is not affected.
  transport.responsePromise?.then(undefined, (error: unknown) => {
    onError(error);
    if (!used) warnUnusedFailure(error);
  });

  function wrap<U>(target: SDKPromise<U>): SDKPromise<U> {
    const use = () => { used = true; return target; };
    return new Proxy(target, {
      get(target, property) {
        switch (property) {
          case "then":
            return (...args: Parameters<Promise<U>["then"]>) =>
              use().then(undefined, reject).then(...args);
          case "catch":
            return (...args: Parameters<Promise<U>["catch"]>) =>
              use().then(undefined, reject).catch(...args);
          case "finally":
            return (...args: Parameters<Promise<U>["finally"]>) =>
              use().then(undefined, reject).finally(...args);
          case "withResponse":
            // Call on the native receiver: its internal asResponse is not a
            // raw-only caller, so it must not finish the span before parsing.
            return () => use().withResponse().catch(reject);
          case "asResponse":
            return () => use().asResponse().then(response => {
              onRawResponse(response);
              return response;
            }, reject);
          case "_thenUnwrap":
            return (transform: (data: U) => unknown) =>
              wrap(target._thenUnwrap(transform));
          default:
            return Reflect.get(target, property, target);
        }
      },
    });
  }
  return wrap(observed);
}
