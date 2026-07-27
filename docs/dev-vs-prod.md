# CraftInk — dev 与 prod 两种启动方式的区别

> 面向在 web 控制台(`apps/web`,Next.js 14.2 + App Router + Ant Design v5)上开发的同学。
> 一句话:**`pnpm dev` 是边写边编译的开发服务器;`pnpm --filter web build && pnpm --filter web start` 是先产出优化后的生产包再伺服。两者性能特征差一个数量级,不能用 dev 的数字评估线上体感。**
> 配套阅读:[quickstart.md](quickstart.md)、[architecture.md](architecture.md)。

---

## 1. TL;DR

| 维度 | `pnpm dev`<br/>(= `next dev --port 3000`) | `pnpm --filter web build && pnpm --filter web start`<br/>(= `next build` → `next start --port 3000`) |
|------|------|------|
| 何时编译路由 | **按需**:首次访问才编译该路由 | **预先**:`build` 时把所有路由全编译完 |
| 产物优化 | 不压缩、不 tree-shake、保留完整 source map | 压缩 + tree-shake + 代码分割 + 静态预渲染 |
| `_rsc` 首次响应(本项目实测) | `/tasks` **3.58s**、`/styles` **2.60s** | 静态路由近乎 0(从预渲染结果取) |
| 路由 `<Link>` 预取 | **关闭** | **开启**(进视口/悬停即预取,点击常 0 等待) |
| Fast Refresh / HMR | ✅ | ❌ |
| 跑 ESLint + tsc | 改完不强制(编辑器/overlay 提示) | `build` **强制全量跑,有 Error 直接失败** |
| 适用场景 | 日常写代码、改样式、调试 | 性能基准、上线前验收、复现真实用户体感 |

---

## 2. 两条命令各自在做什么

### 2.1 `pnpm dev` —— 开发服务器

在 `apps/web` 下跑 `pnpm dev`,等价于 `next dev --port 3000`。它启动一个**带 Fast Refresh 的开发服务器**:

- **按需编译(on-demand compile)**:每个路由在**第一次被访问**时才现场转译它自己 + 它依赖的整棵模块图。这就是为什么"首次点都很慢、再点就快"——第一次在编译并缓存到 `.next`,后续命中缓存。
- **不压缩、带完整 source map**:报错能精确定位到源码行,但产物大、解析慢。
- **路由预取关闭**:`<Link>` 不会预先拉取目标路由的 RSC,所以每次首次导航都要等编译。
- **错误浮层(error overlay)**:编译/运行错误直接叠在页面上。
- **React StrictMode 双调用**:`next.config.ts` 里 `reactStrictMode: true`,dev 下 effect/setup 会执行两次(例如 [AppShell](../apps/web/components/shell/AppShell.tsx) 里的 `ensureWsToken` 首次挂载会触发两次)——这是 dev 故意暴露副作用的,prod 不会。

> 命令里的 `--filter web` 只是 pnpm workspace 的定位写法,作用域限定到 `apps/web` 这个包;在 `apps/web` 目录里直接 `pnpm dev` 是一回事。

### 2.2 `pnpm --filter web build && pnpm --filter web start` —— 生产构建 + 伺服

分两步:

**`next build`(产包):**

- 一次性把**所有路由**都编译完,产出优化后的 `.next`。
- **压缩 + tree-shake + 代码分割**:打印每个路由的体积报告(见下文本项目实测)。
- **静态预渲染**:`○ (Static)` 的路由在 build 时就预渲染好,RSC 结果落盘。
- **强制全量 ESLint + TypeScript 类型检查**:这一步有任何 Error 都会让 build 失败(我们刚踩过:`import/order` 顺序错位直接 `Exit status 1`)。⚠️ **这意味着 dev 里能跑、不代表能 build 上线;上线前一定要过一遍 build。**

**`next start`(伺服):**

- 用 build 产出的 `.next` 启动一个生产服务器。
- 静态路由的 `_rsc` 直接从预渲染结果返回(近乎 0 耗时);动态路由(`ƒ`)按需服务端渲染,但用的是优化后的 bundle。
- **路由预取开启**:`<Link>` 进入视口/悬停时预取目标 RSC,首次点击常常是 0 等待。
- **无 HMR、无错误浮层**:改了代码不会热更,需要重新 `build && start`。

---

## 3. 关键差异(为什么 dev 慢得这么夸张)

dev 慢**不是应用写得慢**,是开发服务器的工作模式决定的。以 `/tasks` 为例:

```
浏览器点 /tasks
        │
        ├─ dev  : 服务器现场转译 TasksView + Sidebar + Topbar + 一堆 antd 组件 ──► 3.58s
        │        (转译完才返回 RSC payload;payload 本身极小)
        │
        └─ prod : 路由 build 时已预渲染 ──► 直接返回 ──► 几十 ms
```

本项目 `/tasks`、`/styles`、`/knowledge`、`/settings` 这 4 个列表页都是 `○ (Static)` 纯客户端取数页面([page.tsx](../apps/web/app/(workspace)/tasks/page.tsx) 只是个渲染客户端 View 的薄壳),布局链里**没有任何服务端取数**。所以:

- dev 下 `_rsc` 的 3.58s **全是 Next 现场转译那棵 antd 模块图的耗时**,跟后端、跟数据库毫无关系。
- prod 下这 4 个路由的 RSC 在 build 时就预渲染好了,`_rsc` 近乎瞬返。

> 结论:**用 `pnpm dev` 的 DevTools 数字去评估首屏性能,是错的方向。** 评估首屏一律用 `build && start`。

---

## 4. prod 下的真实成本:First Load JS(几乎全是 antd)

`next build` 末尾会打印体积报告。本项目实测:

```
Route              Size      First Load JS
/knowledge         25.3 kB   458 kB   ← 最重
/settings/llm      5.71 kB   422 kB
/tasks             6.28 kB   398 kB
/styles            6.72 kB   367 kB
/settings          7.11 kB   259 kB
+ First Load JS shared by all    87.6 kB
```

- shared chunk 才 87.6 kB,但每个路由要 258–458 kB——**差额几乎全是该功能用到的 antd 组件**(Layout / Table / Form / Modal…)。
- 这是 prod 下**唯一还值得继续压缩**的部分。优化方向见文末「下一步」。

---

## 5. 什么时候用哪个

| 场景 | 用哪个 |
|------|--------|
| 日常写功能、改 UI、调样式 | `pnpm dev` |
| Debug、看 source map、要 HMR | `pnpm dev` |
| **评估首屏 / 接口耗时 / 用户体感** | **`build && start`** |
| 上线前验收、复现线上问题 | `build && start` |
| 改了 `next.config.ts` / 依赖版本 | 两者都要**重启进程**才生效 |
| 想看真实 bundle 体积 / 死代码 | `build`(看体积报告,或接 `@next/bundle-analyzer`) |

---

## 6. 在 prod 下复测首屏耗时

```bash
# 1) 产出优化包(会跑 lint + tsc,失败先修)
pnpm --filter web build

# 2) 起生产服务器(默认 3000;占用了就换端口: NEXT_PORT=3001 pnpm --filter web start)
pnpm --filter web start

# 3) 浏览器打开 http://localhost:3000,DevTools → Network,
#    首次点 /tasks /styles /knowledge /settings,看 _rsc 的 Time。
#    预期:从 dev 的 3.58s 掉到几十 ms。
```

> 想不打扰 dev、两个并存:dev 留在 3000,prod 用 `PORT=3001 pnpm --filter web start` 起在 3001,分别对比。

---

## 7. 常见坑

1. **拿 dev 数字评估性能** —— 最高频误区。dev 的 `_rsc` 几秒是编译,不是接口慢。先 `build && start` 再说。
2. **dev 能跑 ≠ 能上线** —— `build` 会强制跑 ESLint + tsc,dev 里被忽略的 `import/order`、类型错误会在这里炸出来。CI / 上线前必过 build。
3. **改了 `next.config.ts` 或装了新依赖** —— dev 和 start 都要**重启**才生效,HMR 不覆盖配置层。
4. **改了代码 prod 没变化** —— `next start` 不监听文件,改完要重新 `build && start`。
5. **缓存诡异** —— `.next` 目录是缓存,切 dev/prod 出现奇怪报错时,删掉 `apps/web/.next` 重来。
6. **dev 下 effect 跑了两次** —— StrictMode 双调用,不是 bug;prod 不会。写副作用时假设会被调用多次(幂等)。
7. **`fetch` 缓存语义只在 prod 生效** —— 本项目列表数据走客户端 React Query([hooks.ts](../apps/web/lib/api/hooks.ts)),不涉及服务端 `fetch` 缓存;若以后在 Server Component 里用 `fetch` + `revalidate`,记得在 prod 下验证,dev 行为不代表线上。

---

## 8. 下一步(若 prod 体感仍想优化)

确认 dev 是元凶后,prod 下还能压缩的就是 First Load JS(antd 体积):

- **动态拆分重 View + Skeleton**:把 [TasksView](../apps/web/features/tasks/TasksView.tsx)、`/knowledge` 的 KnowledgeView 等重客户端组件改成 `next/dynamic` 懒加载,外壳先 paint、View chunk 并行加载。
- **bundle 分析**:`pnpm --filter web add -D @next/bundle-analyzer` 后 `ANALYZE=true pnpm --filter web build`,定位 antd 里能否按需引入。

> 这两步是 prod 首屏的收益来源,跟 dev 慢是两件事——只有先 `build && start` 确认基线,优化才有意义。
