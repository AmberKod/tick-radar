FROM node:22-alpine AS frontend-build
WORKDIR /workspace/frontend
# pnpm 版本由 package.json 的 packageManager 字段固定。
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm run build

FROM nginx:1.28-alpine
COPY --from=frontend-build /workspace/frontend/dist/ /usr/share/nginx/html/
COPY deploy/nginx/default.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
