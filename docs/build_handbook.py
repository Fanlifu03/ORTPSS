from pathlib import Path
import re, json, html
from markdown_it import MarkdownIt
root=Path(r'D:\ORTPSS\ORTPSS-main')
folder=root/'docs'
path=folder/'ORTPSS_接手开发指南.md'
body=path.read_text(encoding='utf-8-sig').split('<!-- GENERATED_APPENDIX -->')[0].rstrip()
def reference(match):
 raw=match.group(1); parts=raw.split('#'); file=root/parts[0]; line=parts[1] if len(parts)>1 else None
 target=file.as_posix()+(':'+line if line else '')
 label=parts[0]+(':'+line if line else '')
 return f'[{label}]({target})'
body=re.sub(r'\[\[([^\]]+)\]\]',reference,body)
model=json.loads(Path(r'D:\ORTPSS\orrtpss-work\models\orrtpss.model.json').read_text(encoding='utf-8-sig'))
body+='\n\n<!-- GENERATED_APPENDIX -->\n\n## 附录 A. 架构图中的 41 个组件\n\n本清单按已有模型列出全部组件及代码入口，状态说明见正文。它不包含每一个内部辅助类。模型中原始行号用于导航，代码变化后需要更新。\n'
for layer in model['layers']:
 body+=f'\n### {layer["label"]}\n\n| 组件 | 职责与当前状态 | 代码入口 |\n| --- | --- | --- |\n'
 for n in model['nodes']:
  if n['layer']!=layer['id']:continue
  evidence=n.get('evidence',[]);evidence=[evidence] if isinstance(evidence,str) else evidence
  links=[]
  for item in evidence:
   rel,ln=item.rsplit(':',1);start=ln.split('-')[0]
   links.append(f'[{Path(rel).name}:{start}]({(root/rel).as_posix()}:{start})')
  detail=n['detail'].replace('|','\\|').replace('\n',' ')
  body+=f'| {n["label"]} | {detail} | '+ '<br>'.join(links)+' |\n'
body+='\n## 附录 B. 服务层 13 种命令\n\n这些是 ServiceManager 的现有 kind，不等同于 13 项已完成的用户功能。参数以当前处理函数签名为准。\n\n| kind | 主要参数 | 行为与限制 |\n| --- | --- | --- |\n'
commands=[('compute','fn、args、kwargs','提交一次性计算；返回值尚未统一送入成果显示'),('stl_import','path、可选 block_name','分配块、异步解析与显示'),('simulation_start','可选 interval、step_fn','启动定时提交；默认步进没有具体仿真计算'),('simulation_stop','无额外参数','停止周期触发'),('simulation_step','无额外参数','同步执行一次步进'),('comm_send','data','发送调用会等待异步任务结果；实际发送函数需注入'),('allocate','block_name','登记分配任务并建块'),('read','block_name、path、可选 default/callback','异步读取；没有自动采用显示通路'),('write','block_name、path、value','写入；当前处理函数调用同步包装'),('display','block_name、path、可选 default','异步读回并送入成果显示'),('resource_monitor','无额外参数','生成快照并回传；快照过程中等待标签读取'),('model_transform','block_name、matrix','矩阵为 16 个有限数值；异步变换、PCA 重算与显示'),('config_apply','config','保存配置副本；各模块是否消费需单独接线')]
for kind,params,detail in commands:body+=f'| `{kind}` | {params} | {detail} |\n'
body+='\n## 附录 C. 文档来源与维护\n\n- 主要事实源：当前 `src/` Python 代码、Qt .ui 文件、Conda 环境定义和冒烟脚本。\n- 辅助事实清单：[facts.md](D:/ORTPSS/orrtpss-work/recon/facts.md)。\n- 辅助架构模型：[orrtpss.model.json](D:/ORTPSS/orrtpss-work/models/orrtpss.model.json)。\n- 架构图：[交互网页](D:/ORTPSS/orrtpss-architecture/orrtpss.html)、[SVG](D:/ORTPSS/orrtpss-architecture/orrtpss.svg)。\n- 本文包含当前实现说明、静态阅读发现和扩展建议；扩展建议不代表已修改应用。\n- 维护时优先复查 main.py 的装配、服务分发表和 GUI 结果分发，然后更新本文的功能状态及组件清单。\n'
path.write_text(body+'\n',encoding='utf-8')
md=MarkdownIt('commonmark',{'html':True}).enable('table')
tokens=md.parse(body);toc=[];number=0
for i,t in enumerate(tokens):
 if t.type=='heading_open':
  number+=1;anchor=f'section-{number}';t.attrSet('id',anchor)
  if t.tag=='h2':toc.append((anchor,tokens[i+1].content))
rendered=md.renderer.render(tokens,md.options,{})
svg=Path(r'D:\ORTPSS\orrtpss-architecture\orrtpss.svg').read_text(encoding='utf-8').split('\n',1)[1]
rendered=re.sub(r'<img[^>]*alt="ORTPSS 架构总览"[^>]*>',lambda _:svg,rendered)
# Browser links use file URLs; Markdown keeps absolute clickable workspace paths.
rendered=re.sub(r'href="([A-Za-z]:/[^"\n]+)"',lambda x:'href="file:///'+re.sub(r':\d+$','',x.group(1))+'"',rendered)
nav=''.join(f'<a href="#{a}">{html.escape(t)}</a>' for a,t in toc)
css='''*{box-sizing:border-box}html{scroll-behavior:smooth;scroll-padding-top:24px}body{margin:0;background:#f1f5f9;color:#334155;font-family:"Segoe UI","Microsoft YaHei",sans-serif;line-height:1.85}aside{position:fixed;inset:0 auto 0 0;width:260px;background:#0f172a;color:#cbd5e1;padding:28px 22px;overflow:auto}aside strong{display:block;color:white;font-size:22px;letter-spacing:1px}aside p{font-size:12px;color:#94a3b8;margin:8px 0 20px}aside a{display:block;color:#cbd5e1;text-decoration:none;font-size:12px;padding:7px 0;border-bottom:1px solid #1e293b}aside a:hover{color:#67e8f9}main{margin-left:260px;padding:40px;max-width:1500px}article{background:white;border:1px solid #e2e8f0;border-radius:18px;padding:42px 48px;box-shadow:0 8px 32px #0f172a06}h1{color:#0f172a;font-size:34px;line-height:1.35;margin:0 0 24px}h2{font-size:24px;color:#0f172a;border-top:1px solid #e2e8f0;padding-top:30px;margin-top:44px;line-height:1.5}h3{font-size:18px;color:#0f766e;margin-top:28px}a{color:#2563eb;text-underline-offset:3px;overflow-wrap:anywhere}p,li{font-size:15px}table{width:100%;border-collapse:collapse;margin:20px 0;font-size:13px;line-height:1.7;table-layout:auto}th{background:#f8fafc;color:#475569;text-align:left;font-weight:600}th,td{border:1px solid #e2e8f0;padding:10px 12px;vertical-align:top;overflow-wrap:anywhere}tbody tr:nth-child(even){background:#fcfdff}code{font-family:Consolas,monospace;font-size:.9em;background:#eff6ff;color:#1e40af;border-radius:4px;padding:2px 4px;overflow-wrap:anywhere}pre{background:#0f172a;border-radius:12px;padding:18px 22px;overflow:auto;line-height:1.6}pre code{background:none;color:#e2e8f0;padding:0;font-size:13px}blockquote{margin:18px 0;padding:12px 20px;border-left:4px solid #0891b2;background:#ecfeff;border-radius:0 8px 8px 0}blockquote p{font-size:13px;margin:6px 0}svg{width:100%;height:auto;border:1px solid #e2e8f0;border-radius:12px}.component{cursor:default}footer{color:#94a3b8;font-size:12px;margin-top:22px}@media(max-width:1000px){aside{position:static;width:auto}aside nav{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 12px}main{margin:0;padding:18px}article{padding:24px 20px}h1{font-size:28px}table{font-size:12px}th,td{padding:8px}}@media print{aside{display:none}main{margin:0;padding:0;max-width:none}article{border:0;box-shadow:none;padding:0}h2,h3{break-after:avoid}pre,blockquote{break-inside:avoid}body{background:white}a{color:inherit}thead{display:table-header-group}}'''
page='<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ORTPSS 接手开发指南</title><style>'+css+'</style></head><body><aside><strong>ORTPSS</strong><p>接手开发指南<br>当前代码说明 · 2026-10-09</p><nav>'+nav+'</nav></aside><main><article>'+rendered+'</article><footer>离线阅读版 · 配套 Markdown 可继续编辑 · 本次未运行应用或测试</footer></main></body></html>'
output=folder/'ORTPSS_接手开发指南.html';output.write_text(page,encoding='utf-8')
print('Markdown:',path)
print('HTML:',output)
print('Characters:',len(body),'Components:',len(model['nodes']),'Service commands:',len(commands))
