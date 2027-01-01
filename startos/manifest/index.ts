import { setupManifest } from '@start9labs/start-sdk'

export const manifest = setupManifest({
  id: 'xbt-compass',
  title: 'XBT Compass',
  license: 'mit',
  packageRepo: 'https://github.com/hba-qiyn/xbt-rental-price',
  upstreamRepo: 'https://github.com/hba-qiyn/xbt-rental-price',
  marketingUrl: 'https://github.com/hba-qiyn/xbt-rental-price',
  donationUrl: null,
  description: {
    short: { en_US: 'The cheapest way to get XBT: rent, mine or buy' },
    long: {
      en_US:
        'XBT Compass compares what one XBT costs by renting BLAKE2b hashrate, mining at home or buying it, from live prices, the network difficulty and the rental market. It only reads public figures, so it cannot rent or buy anything or affect mining.',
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
