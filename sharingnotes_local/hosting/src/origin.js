import { AsyncLocalStorage } from 'node:async_hooks';

// This private host is resolved by the local data binding inside SonaLore.
export const ORIGIN = 'http://sharingnotes.local';
const readerOrigin = new AsyncLocalStorage();
export const withReaderOrigin = (origin, action) => readerOrigin.run(origin, action);
export const readerUrl = path => (readerOrigin.getStore() || '') + '/sharingnotes' + path;
export const noteUrl = id => readerUrl('/?note=' + encodeURIComponent(id));
