#pragma once
// Force-included for every translation unit so NimBLE C/C++ and the application
// share the same capacities. The Arduino SDK defines these unconditionally;
// load it first, then override only roles/capacity unused by our single client.
#include <sdkconfig.h>
#if (defined(LED_BLE_ENABLED) && LED_BLE_ENABLED) || (defined(LED_BLE_ONLY) && LED_BLE_ONLY)
// Remove old aliases as well: nimconfig_rename.h otherwise re-enables roles.
#undef CONFIG_NIMBLE_ROLE_CENTRAL
#undef CONFIG_NIMBLE_ROLE_OBSERVER
#undef CONFIG_BT_NIMBLE_ROLE_CENTRAL
#define CONFIG_BT_NIMBLE_ROLE_CENTRAL 0
#undef CONFIG_BT_NIMBLE_ROLE_OBSERVER
#define CONFIG_BT_NIMBLE_ROLE_OBSERVER 0
#undef CONFIG_BT_NIMBLE_MAX_CONNECTIONS
#define CONFIG_BT_NIMBLE_MAX_CONNECTIONS 1
// Peripheral + broadcaster, security manager (old bonds), buffers and task
// stack retain their SDK/library settings. Advertising needs the broadcaster role.
#endif
