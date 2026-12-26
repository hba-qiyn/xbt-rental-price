import { setupManifest } from '@start9labs/start-sdk'

export const manifest = setupManifest({
  id: 'xbt-rental-price',
  title: 'XBT Rental Price',
  license: 'mit',
  packageRepo: 'https://github.com/hba-qiyn/xbt-rental-price',
  upstreamRepo: 'https://github.com/hba-qiyn/xbt-rental-price',
  marketingUrl: 'https://github.com/hba-qiyn/xbt-rental-price',
  donationUrl: null,
  description: {
    short: { en_US: 'What to pay for rented XBT hashrate, live' },
    long: {
      en_US:
        'XBT Rental Price works out the most to pay for rented BLAKE2b hashrate from live XBT and BTC prices, the network difficulty and the rental market. It only reads public figures, so it cannot rent anything or affect mining.',
    },
  },
  volumes: ['main'],
  images: {
    main: {
      source: { dockerBuild: { dockerfile: 'Dockerfile', workdir: '.' } },
      arch: ['x86_64', 'aarch64'],
    },
  },
})
