import type { APIRoute } from "astro";
import { getCollection } from "astro:content";

export const prerender = true;

function cleanMarkdown(markdown: string) {
  return markdown
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/<[^>]+>/g, " ")
    .replace(/^\s*\|?\s*:?-{3,}.*$/gm, " ")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/[>*_`~|]/g, " ")
    .replace(/^\s*[-+]\s+/gm, "")
    .replace(/^\s*\d+\.\s+/gm, "")
    .replace(/\s+/g, " ")
    .trim();
}

function splitText(text: string, maxLength = 1100) {
  const words = text.split(/\s+/);
  const chunks: string[] = [];
  let chunk = "";

  for (const word of words) {
    if (chunk && `${chunk} ${word}`.length > maxLength) {
      chunks.push(chunk);
      chunk = word;
    } else {
      chunk = chunk ? `${chunk} ${word}` : word;
    }
  }

  if (chunk) chunks.push(chunk);
  return chunks;
}

export const GET: APIRoute = async () => {
  const posts = await getCollection("blog");
  const articles = posts.flatMap((post) => {
    const sections = (post.body ?? "").split(/(?=^#{1,3}\s)/m);

    return sections.flatMap((sectionBody, sectionIndex) => {
      const heading = sectionBody.match(/^#{1,3}\s+(.+)$/m)?.[1]?.trim();
      const content = cleanMarkdown(sectionBody);
      if (!content) return [];

      return splitText(content).map((chunk, chunkIndex) => ({
        id: `article-${post.id}-${sectionIndex}-${chunkIndex}`,
        title: post.data.title,
        section: heading,
        content: chunk,
        url: `/blog/${post.id}`,
        keywords: [
          ...(post.data.keywords ?? []),
          ...(post.data.tags ?? []),
          ...(post.data.category ? [post.data.category] : []),
          ...(heading ? [heading] : []),
        ],
        sourceType: "article" as const,
      }));
    });
  });

  return new Response(JSON.stringify({ articles }), {
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "public, max-age=3600",
    },
  });
};
