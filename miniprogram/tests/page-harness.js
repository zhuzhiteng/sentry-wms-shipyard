const path = require('node:path');

// Shared harness for the mini-program page tests: stub page dependencies,
// load a `Page({...})` definition and give it a `setData` like a real page.
function installMock(relativePath, exports) {
  const modulePath = require.resolve(path.resolve(__dirname, '..', relativePath));
  require.cache[modulePath] = {
    id: modulePath,
    filename: modulePath,
    loaded: true,
    exports,
  };
}

function loadPage(relativePath) {
  let definition;
  global.Page = (config) => {
    definition = config;
  };
  const pagePath = require.resolve(path.resolve(__dirname, '..', relativePath));
  delete require.cache[pagePath];
  require(pagePath);
  return definition;
}

function instantiate(definition) {
  const page = {
    ...definition,
    data: JSON.parse(JSON.stringify(definition.data)),
    setData(patch) {
      this.data = { ...this.data, ...patch };
    },
  };
  return page;
}

function installMemoryStorage(wx) {
  const values = new Map();
  wx.getStorageSync = (key) => values.get(key);
  wx.setStorageSync = (key, value) => values.set(key, value);
  wx.removeStorageSync = (key) => values.delete(key);
  return values;
}

module.exports = {
  installMemoryStorage,
  installMock,
  instantiate,
  loadPage,
};
