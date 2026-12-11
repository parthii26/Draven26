"""Security primitives that guard provider credentials.

Kept as a package rather than another module under ``app/adapters`` because this
is not a provider adapter: it holds no provider knowledge, makes no network call
and knows nothing about Deepgram, Groq, Sarvam, Dograh or Vobiz. It encrypts an
opaque string and authenticates it, which is exactly what a key store needs.
"""
