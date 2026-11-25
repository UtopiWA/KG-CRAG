FROM node:22-alpine AS build
WORKDIR /workspace
COPY ui/package.json ui/package-lock.json ./
RUN npm ci
COPY ui/ ./
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.28-alpine
COPY ui/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /workspace/dist/ /usr/share/nginx/html/
EXPOSE 7860
