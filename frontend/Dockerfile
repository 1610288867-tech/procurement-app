# 前端镜像（M19 / 阶段 1：交付底座）
#
# 两阶段：Node 里构建静态资源 → nginx 只放 dist。
# 运行时容器里没有 node_modules、没有源码，只有一个 nginx 和几十 KB 的静态文件。
#
# 反代写在 nginx.conf 里，而不是让浏览器直连后端：
#   同源 → 不需要 CORS，也不会有"生产环境忘了配 Access-Control-Allow-Origin"这类问题。

FROM node:24-alpine AS build

WORKDIR /app

# 先拷清单再装依赖：改源码不会让 npm ci 层失效
COPY package.json package-lock.json ./
RUN npm ci

# .dockerignore 挡掉 node_modules / dist / 本地配置，剩下的都是构建需要的
COPY . .
RUN npm run build

FROM nginx:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80

# busybox wget 自带，不需要额外装包
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1/ || exit 1
