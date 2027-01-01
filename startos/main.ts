import { sdk } from './sdk'
import { uiPort } from './utils'

export const main = sdk.setupMain(async ({ effects }) =>
  sdk.Daemons.of(effects).addDaemon('compass', {
    subcontainer: sdk.SubContainer.of(
      effects,
      { imageId: 'main' },
      sdk.Mounts.of().mountVolume({
        volumeId: 'main',
        subpath: null,
        mountpoint: '/data',
        readonly: false,
      }),
      'compass',
    ),
    exec: {
      command: sdk.useEntrypoint(),
      env: { PORT: String(uiPort), SETTINGS: '/data/settings.json' },
    },
    ready: {
      display: 'Web Interface',
      fn: () =>
        sdk.healthCheck.checkPortListening(effects, uiPort, {
          successMessage: 'The page is ready',
          errorMessage: 'The page is not ready',
        }),
    },
    requires: [],
  }),
)
