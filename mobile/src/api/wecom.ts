// Mobile uses the independent app only for OAuth; no JS-SDK is registered.
export const insideWeCom = () => /wxwork/i.test(navigator.userAgent);
