const { defineConfig } = require('@vue/cli-service')
const YAML = require('yaml')
const fs = require("fs");
const path = require('path')
const configPath = path.resolve(__dirname, '../config.yaml')
const file = fs.readFileSync(configPath, 'utf8')
config = YAML.parse(file)

module.exports = defineConfig({
  transpileDependencies: true,
  devServer: {
    host: config["host"]["frontend"],
    port: config["port"]["frontend"], // 端口
    historyApiFallback: true,
    // 本地开发跨源说明：后端 CORS 白名单只放行 :3000（生产端口）。
    // dev 换端口时把 VUE_APP_BACKEND_PORT 指到 dev 端口自身，
    // 由下面的代理同源转发到后端，避免依赖后端 CORS。
    proxy: {
      "/api": { target: `http://localhost:${config["port"]["backend"]}` },
      "/_uploads": { target: `http://localhost:${config["port"]["backend"]}` },
      "/result_imgs": { target: `http://localhost:${config["port"]["backend"]}` },
      "/pre_imgs": { target: `http://localhost:${config["port"]["backend"]}` },
    },
  },
  
  // transpileDependencies: ['@arcgis']
})
