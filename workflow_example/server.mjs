import { execFile } from "node:child_process";
import { promisify } from "node:util";
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { fileURLToPath } from "node:url";

const ROOT = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = process.env.GNF_ROOT || process.cwd();
const INDEX_PATH = path.join(ROOT, "index.html");

const USAGE_GUIDE = `
      <h2 id="usage-title">使用与自定义</h2>

      <h3>启动、拍板与恢复</h3>
      <ol>
        <li>在有初始提交的 Git 项目根目录启动 Claude Code。准备配置中启用的角色 CLI，并确认它们可在终端运行。</li>
        <li>输入 <code>/dev 给日报增加日期筛选</code> 开始任务。流程会摸底、出方案，涉及界面时还会生成原型。</li>
        <li>收到方案摘要后，以「拍板」开头回复即可进入实施。需要调整时直接回复修改意见，等待更新后的方案。</li>
        <li>中断后输入 <code>/dev resume</code> 继续当前任务。输入 <code>/dev abandon</code> 可放弃当前任务并归档。</li>
      </ol>

      <h3>按用途选择修改的文件</h3>
      <p>修改前在项目根目录运行 <code>gnf task current</code>，确认没有进行中的任务。</p>
      <dl class="usage-files">
        <div>
          <dt>只改本机的模型或执行器</dt>
          <dd>创建 <code>.claude/workflow/config.local.json</code>，填写有差异的字段。此文件已加入 Git 忽略规则。在 <code>roles.&lt;role&gt;</code> 下用 <code>runner</code> 选择 <code>codex</code>、<code>claude</code> 或 <code>agy</code>，用 <code>model</code> 指定模型。<code>null</code> 或 <code>"default"</code> 会沿用对应 CLI 的默认模型，适合直接在 Claude 或 Codex 里切换默认模型。角色写死了模型名时，改名后要同步更新该字段。</dd>
        </div>
        <div>
          <dt>设置项目的默认角色和检查命令</dt>
          <dd>编辑 <code>.claude/workflow/config.json</code>。<code>runners.&lt;runner&gt;.bin</code> 可指定可执行文件，<code>timeout</code> 以秒为单位，<code>fallback</code> 可指定主执行器失败后的备用执行器和模型。用 <code>verify_commands</code> 添加项目级验收命令，用 <code>release_commands</code> 指定合并基线前的检查。发布检查为空时沿用验收命令和派活单里的测试命令。</dd>
        </div>
        <div>
          <dt>调整各角色的产出要求</dt>
          <dd>编辑 <code>gallnut-flow/gnf/core/templates/</code> 下的对应 Markdown。独立方案用 <code>planner.md</code>，方案合成用 <code>synthesizer.md</code>，接口与派活单生成用 <code>architect.md</code>，前后端执行用 <code>dispatch.md</code>，独立审查用 <code>reviewer.md</code>。保留模板中的占位符和脚本校验所需的章节。</dd>
        </div>
        <div>
          <dt>调整流程、闸门或钩子</dt>
          <dd><code>.claude/commands/dev.md</code> 定义 <code>/dev</code> 的执行顺序，<code>gnf task</code> 校验阶段和归档，<code>gnf dispatch</code> 实现调度、验收和合并。钩子由 <code>.claude/settings.json</code> 注册、由 <code>gnf hook</code> 执行。改动后跑自检，修改钩子注册后重新打开 Claude Code 会话。</dd>
        </div>
      </dl>

      <h3>从角色配置到一次实际调用</h3>
      <p>例如 <code>/dev</code> 进入审查阶段时会调用 <code>gnf dispatch review</code>。调度器解析 <code>roles.reviewer</code>，用 <code>runners</code> 找到 CLI，再把审查提示词和模型参数传给该进程。已有阶段可以换执行器；增加阶段或接入第四种 CLI 需要实现对应的调度逻辑。</p>
      <p><code>model</code> 填 CLI 接受的完整 ID，保留大小写、空格和连字符。<code>reasoning_effort</code> 可选，填该 CLI 和模型支持的档位。Codex 接收 <code>-c model_reasoning_effort</code>，Claude 和 agy 接收 <code>--effort</code>。省略或设为 <code>null</code> 时沿用 CLI 的强度设置。备用执行器有独立的模型和强度。</p>
      <p>在项目根目录运行以下命令可查看当前终端解析出的角色、方案槽位和强度。页面下方的角色表使用同一条命令，读取启动网页服务的环境。一次派活额外传入的参数，以那次调用为准。</p>
      <pre class="layout-tree">gnf dispatch config</pre>
      <h3>配置示例</h3>
      <p>把下面的 JSON 写入 <code>.claude/workflow/config.local.json</code> 可在本机试用。文件已有配置时，合入示例中需要的字段。要作为项目默认值时，将所需字段合入 <code>config.json</code>。示例中的检查命令对应本仓库的前端 workspace。</p>
      <pre class="layout-tree">{
  "roles": {
    "reviewer": { "runner": "codex", "model": null, "reasoning_effort": "high" },
    "backend": { "fallback": { "runner": "claude", "model": null } }
  },
  "verify_commands": ["npm test --workspace frontend"],
  "release_commands": ["npm run build --workspace frontend"]
}</pre>
      <p>执行器和模型的优先级从高到低为 CLI 参数、环境变量、本机覆盖、项目配置、内置默认。环境变量可用 <code>WF_REVIEWER_RUNNER</code>、<code>WF_REVIEWER_MODEL</code> 或方案槽位的 <code>WF_PLAN_PLAN_1_MODEL</code>。JSON 对象按字段合并，数组整项替换。修改 <code>roles.planners</code> 时请写入所有要保留的槽位。</p>

      <h3>终端命令速查</h3>
      <p>以下命令在项目根目录运行。先用 <code>current</code> 查到任务 ID，再把示例中的 <code>TASK_ID</code> 设为实际 ID。</p>
      <pre class="layout-tree">gnf task current
TASK_ID=20261211-report-filter</pre>
      <dl class="usage-commands">
        <div>
          <dt>看阶段、产物和拍板状态</dt>
          <dd><pre class="layout-tree">gnf task status "$TASK_ID"
gnf task check "$TASK_ID"</pre></dd>
        </div>
        <div>
          <dt>重跑一个方案槽位，再合成现有方案（将 plan-1 换成配置中的槽位名）</dt>
          <dd><pre class="layout-tree">gnf dispatch plan "$TASK_ID" --planner plan-1 --only planners --runner codex --model default
gnf dispatch plan "$TASK_ID" --only synthesize</pre></dd>
        </div>
        <div>
          <dt>已拍板且定接口后，返工、验收与审查</dt>
          <dd><pre class="layout-tree">gnf dispatch backend "$TASK_ID" --rework
gnf dispatch verify "$TASK_ID"
gnf dispatch review "$TASK_ID" --runner claude --model default</pre>
          <p><code>--rework</code> 读取审查记录里的「必须改」，也可用 <code>--rework-note "修复说明"</code> 指定返工要求。有一份派活单就只派对应角色，有两份时先用 <code>overlap</code> 判断是否并行。<code>verify</code> 检查回执、合并角色分支并重新验收；之后需要重新运行独立审查。<code>release</code> 检查拍板、验收通过数和审查中的必须改项，再执行发布前检查。</p></dd>
        </div>
        <div>
          <dt>改完配置后自检，或查看命令参数</dt>
          <dd><pre class="layout-tree">gnf doctor
gnf dispatch --help
gnf dispatch plan --help</pre></dd>
        </div>
      </dl>

      <h3>接入其他项目</h3>
      <p>在目标 Git 项目运行 <code>gnf init</code>，再用 <code>gnf doctor</code> 检查环境。重新启动 Claude Code 后使用 <code>/dev</code>。</p>
`;

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if ((arg === "--port" || arg === "-p") && argv[i + 1]) {
      out.port = argv[++i];
    } else if ((arg === "--host" || arg === "-H") && argv[i + 1]) {
      out.host = argv[++i];
    }
  }
  return out;
}

const cliArgs = parseArgs(process.argv.slice(2));
const HOST = cliArgs.host || process.env.HOST || "0.0.0.0";
const parsedPort = Number.parseInt(cliArgs.port || process.env.PORT || "4173", 10);
const PORT = Number.isInteger(parsedPort) && parsedPort > 0 && parsedPort <= 65535 ? parsedPort : 4173;

const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon",
};

const VIRTUAL_IFACE_RE = /^(?:docker\d*|br-[a-z0-9]+|veth[a-z0-9]+|virbr\d*|cni\d*|flannel\.\d+|kube-ipvs\d*)$/i;
const VPN_IFACE_RE = /^(?:tailscale\d*|wg\d*|tun\d*|tap\d*|utun\d*|zt[a-z0-9]+)$/i;

function resolveSafePath(rawUrl) {
  let pathname;
  try {
    pathname = decodeURIComponent((rawUrl || "/").split("?")[0]);
  } catch {
    return null;
  }
  const rel = pathname === "/" ? "index.html" : pathname.replace(/^\/+/, "");
  const full = path.resolve(ROOT, rel);
  if (full !== ROOT && !full.startsWith(ROOT + path.sep)) {
    return null;
  }
  return full;
}

function getLanEndpoints(port) {
  const endpoints = [];
  const nets = os.networkInterfaces();
  for (const [iface, entries] of Object.entries(nets)) {
    if (VIRTUAL_IFACE_RE.test(iface)) {
      continue;
    }
    for (const info of entries || []) {
      if (info.family !== "IPv4" || info.internal) {
        continue;
      }
      const kind = VPN_IFACE_RE.test(iface) ? "vpn" : "lan";
      endpoints.push({
        iface,
        address: info.address,
        kind,
        label: kind === "vpn" ? "VPN/组网" : "局域网",
        url: `http://${info.address}:${port}`,
      });
    }
  }
  endpoints.sort((a, b) => (a.kind === b.kind ? a.iface.localeCompare(b.iface) : a.kind === "lan" ? -1 : 1));
  return endpoints;
}

const runFile = promisify(execFile);

async function getWorkflowSnapshot() {
  const python = process.env.GNF_PYTHON;
  const args = ["dispatch", "--root", REPO_ROOT, "config"];
  const { stdout } = await runFile(python || "gnf", python ? ["-I", "-m", "gnf", ...args] : args, {
    timeout: 5000,
  });
  return JSON.parse(stdout);
}

function sendJson(res, status, payload) {
  const body = Buffer.from(JSON.stringify(payload, null, 2), "utf-8");
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": body.length,
    "Cache-Control": "no-cache",
  });
  res.end(body);
}

const server = http.createServer(async (req, res) => {
  if (req.method !== "GET" && req.method !== "HEAD") {
    res.writeHead(405, { "Content-Type": "text/plain; charset=utf-8" });
    res.end("Method Not Allowed");
    return;
  }

  const pathname = (req.url || "/").split("?")[0];
  if (pathname === "/api/info") {
    if (req.method === "HEAD") {
      res.writeHead(200, { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-cache" });
      res.end();
      return;
    }
    let workflow;
    try {
      workflow = await getWorkflowSnapshot();
    } catch {
      workflow = null;
    }
    sendJson(res, 200, {
      host: HOST,
      port: PORT,
      lanUrls: HOST === "0.0.0.0" || HOST === "::" ? getLanEndpoints(PORT) : [],
      workflow,
    });
    return;
  }

  const target = resolveSafePath(req.url);
  if (!target) {
    res.writeHead(403, { "Content-Type": "text/plain; charset=utf-8" });
    res.end("Forbidden");
    return;
  }

  if (target === INDEX_PATH) {
    fs.readFile(target, "utf-8", (err, template) => {
      if (err) {
        res.writeHead(err.code === "ENOENT" ? 404 : 500);
        res.end();
        return;
      }
      const body = template.replace(
        /<!-- usage-guide:start -->[\s\S]*?<!-- usage-guide:end -->/,
        () => USAGE_GUIDE,
      );
      res.writeHead(200, {
        "Content-Type": MIME_TYPES[".html"],
        "Content-Length": Buffer.byteLength(body),
        "Cache-Control": "no-cache",
      });
      res.end(req.method === "HEAD" ? undefined : body);
    });
    return;
  }

  fs.stat(target, (err, stat) => {
    if (err || !stat.isFile()) {
      res.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" });
      res.end("Not Found");
      return;
    }

    const ext = path.extname(target).toLowerCase();
    res.writeHead(200, {
      "Content-Type": MIME_TYPES[ext] || "application/octet-stream",
      "Content-Length": stat.size,
      "Cache-Control": "no-cache",
    });

    if (req.method === "HEAD") {
      res.end();
      return;
    }
    fs.createReadStream(target).pipe(res);
  });
});

server.on("error", (err) => {
  console.error(`启动失败: ${err.message}`);
  process.exit(1);
});

server.listen(PORT, HOST, () => {
  console.log(`workflow_example 静态服务已启动（监听 ${HOST}:${PORT}）`);
  console.log(`  本机访问:   http://127.0.0.1:${PORT}`);
  if (HOST === "0.0.0.0" || HOST === "::") {
    const endpoints = getLanEndpoints(PORT);
    if (endpoints.length === 0) {
      console.log("  局域网访问: 未检测到可用的非回环 IPv4 网卡");
    } else {
      for (const ep of endpoints) {
        console.log(`  ${ep.label}访问: ${ep.url} (${ep.iface})`);
      }
    }
  }
});

for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => {
    server.close(() => process.exit(0));
  });
}
