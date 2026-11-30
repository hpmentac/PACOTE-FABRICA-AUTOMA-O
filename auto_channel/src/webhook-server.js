// Shim de compatibilidade com o Syntax.
//
// O Syntax pré-preenche o "Script de entrada" da automação com o caminho PADRÃO
// `src/webhook-server.js`. O auto_channel, porém, recebe os webhooks pela bridge
// (`bridge/webhook-bridge.js`). Este arquivo apenas inicia a bridge — assim a
// automação FUNCIONA com o entry padrão, e um leigo NÃO precisa trocar o campo.
//
// A bridge lê a porta de WEBHOOK_PORT (injetada pelo Syntax) ou de bridge-config.json,
// auto-descobre os canais em channels/*.json e sobe o worker sozinha (manageWorker).
require("../bridge/webhook-bridge").main();
