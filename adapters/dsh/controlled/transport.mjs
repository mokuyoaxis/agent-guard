// One isolated Node process owns exactly one dispatcher and one route.
export function bindTransport(undici, baseUrl) {
  const origin = baseUrl && new URL(baseUrl).origin;
  const legacyKey = Symbol.for("undici.globalDispatcher.1");
  let enabled = false;
  let failure;

  class Response extends undici.DecoratorHandler {
    onResponseStart(controller, status, ...rest) {
      if (status < 300 || status >= 400) {
        return super.onResponseStart(controller, status, ...rest);
      }
      // Connection errors can trigger SDK retries. Deliver a terminal client
      // error with neither the redirect's headers nor its body.
      failure = "REDIRECT_REFUSED";
      this.denied = true;
      return super.onResponseStart({
        rawHeaders: [], resume: () => controller.resume(), pause: () => controller.pause(),
      }, 403, {}, "Forbidden");
    }

    onResponseData(...args) {
      if (!this.denied) return super.onResponseData(...args);
    }

    onResponseError(...args) {
      // A transport error does not prove that the peer never received the
      // request. Refuse further dispatches for this task, including SDK retries.
      failure ??= "TRANSPORT_FAILED";
      return super.onResponseError(...args);
    }
  }

  const dispatcher = new undici.Agent().compose(dispatch => (options, handler) => {
    check();
    if (!enabled || new URL(options.origin).origin !== origin ||
        options.method !== "POST" || options.path !== "/v1/chat/completions") {
      failure = "ROUTE_REFUSED";
      throw new Error(failure);
    }
    return dispatch(options, new Response(handler));
  });
  undici.setGlobalDispatcher(dispatcher);
  const legacy = globalThis[legacyKey];
  function check() {
    if (!legacy || undici.getGlobalDispatcher() !== dispatcher || globalThis[legacyKey] !== legacy) {
      failure = "TRANSPORT_INACTIVE";
    }
    if (failure) throw new Error(failure);
  }
  check();
  return {
    check,
    enable() {
      check();
      if (!origin) throw new Error("OFFLINE");
      enabled = true;
    },
    get failure() { return failure; },
  };
}
