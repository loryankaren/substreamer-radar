/**
 * Jest runtime setup for Expo/React Native.
 *
 * We intentionally mock `expo-sqlite` to avoid loading native bindings in Jest.
 * The app's persistence layer already has a fallback path for tests when SQLite
 * is unavailable.
 */

jest.mock('expo-sqlite', () => ({
  openDatabaseSync() {
    throw new Error('mocked');
  },
}));

// `expo-crypto` normally bridges to a native module. In Jest we provide a Node-backed shim.
jest.mock('expo-crypto', () => {
  // eslint-disable-next-line @typescript-eslint/no-var-requires
  const nodeCrypto = require('crypto') as typeof import('crypto');

  const CryptoEncoding = {
    HEX: 'hex',
    BASE64: 'base64',
  } as const;

  const CryptoDigestAlgorithm = {
    MD5: 'MD5',
    SHA1: 'SHA-1',
    SHA256: 'SHA-256',
    SHA384: 'SHA-384',
    SHA512: 'SHA-512',
  } as const;

  const mapAlg = (alg: string) => {
    switch (alg) {
      case CryptoDigestAlgorithm.MD5:
        return 'md5';
      case CryptoDigestAlgorithm.SHA1:
        return 'sha1';
      case CryptoDigestAlgorithm.SHA256:
        return 'sha256';
      case CryptoDigestAlgorithm.SHA384:
        return 'sha384';
      case CryptoDigestAlgorithm.SHA512:
        return 'sha512';
      default:
        return 'sha256';
    }
  };

  function getRandomValues<T extends Uint8Array | Int8Array | Uint16Array | Int16Array | Uint32Array | Int32Array>(
    array: T
  ): T {
    const buf = nodeCrypto.randomBytes(array.byteLength);
    array.set(buf);
    return array;
  }

  async function getRandomBytesAsync(byteCount: number): Promise<Uint8Array> {
    return Uint8Array.from(nodeCrypto.randomBytes(byteCount));
  }

  async function digestStringAsync(
    algorithm: string,
    data: string,
    options?: { encoding?: (typeof CryptoEncoding)[keyof typeof CryptoEncoding] }
  ): Promise<string> {
    const enc = options?.encoding === CryptoEncoding.BASE64 ? 'base64' : 'hex';
    return nodeCrypto.createHash(mapAlg(algorithm)).update(String(data)).digest(enc);
  }

  return {
    CryptoEncoding,
    CryptoDigestAlgorithm,
    getRandomValues,
    getRandomBytesAsync,
    digestStringAsync,
    randomUUID: nodeCrypto.randomUUID ? () => nodeCrypto.randomUUID() : undefined,
  };
});

