export type ChatKnowledgeItem = {
  id: string;
  title: string;
  content: string;
  url: string;
  keywords: string[];
  section?: string;
  sourceType?: "business" | "article";
};

// Isi ini berdiri sendiri dan tidak mengambil
// konten dari artikel blog. Lengkapi atau koreksi sebelum chatbot dipakai live.
export const chatKnowledge: ChatKnowledgeItem[] = [
  {
    id: "profil-netmediatop",
    title: "Profil Netmediatop",
    content:
      "Netmediatop membantu bisnis mengembangkan pemasaran digital, mulai dari SEO dan pembuatan website hingga media sosial dan pengelolaan iklan.",
    url: "/about",
    keywords: ["profil", "tentang", "netmediatop", "bisnis", "digital marketing"],
    sourceType: "business",
  },
  {
    id: "daftar-layanan",
    title: "Daftar layanan Netmediatop",
    content:
      "Bisa pilih dari beberapa layanan: pembuatan website, SEO, pengelolaan Google Ads atau Meta Ads, konten media sosial, dan penulisan artikel blog. Kalau kamu ceritakan kebutuhan bisnisnya, tim bisa bantu arahkan ke layanan yang paling sesuai.",
    url: "/services",
    keywords: ["layanan", "jasa", "tersedia", "daftar layanan", "service"],
    sourceType: "business",
  },
  {
    id: "layanan-website",
    title: "Jasa pembuatan website",
    content:
      "Netmediatop bisa membantu membuat website profesional, termasuk website company profile. Ceritakan jenis bisnis dan tujuan websitenya supaya kebutuhan serta penawarannya bisa dibahas dengan tim.",
    url: "/services/jasa-pembuatan-website",
    keywords: ["website", "web", "company profile", "pembuatan", "desain"],
    sourceType: "business",
  },
  {
    id: "layanan-seo",
    title: "Jasa SEO",
    content:
      "Netmediatop membantu bisnis meningkatkan visibilitas organik di mesin pencari lewat SEO. Langkah awal dan ruang lingkupnya disesuaikan dengan kondisi website serta tujuan bisnismu.",
    url: "/services/jasa-seo",
    keywords: ["seo", "google", "organik", "trafik", "pencarian"],
    sourceType: "business",
  },
  {
    id: "layanan-google-ads",
    title: "Jasa Google Ads",
    content:
      "Netmediatop dapat membantu mengelola Google Ads. Besaran anggaran dan cakupan kampanye dibicarakan berdasarkan target yang ingin dicapai.",
    url: "/services/jasa-iklan-google-ads",
    keywords: ["google ads", "iklan google", "iklan", "kampanye", "budget"],
    sourceType: "business",
  },
  {
    id: "layanan-meta-ads",
    title: "Jasa iklan Facebook dan Meta Ads",
    content:
      "Netmediatop bisa membantu menyiapkan dan mengelola iklan Facebook atau Meta Ads. Platform, target, dan anggaran disesuaikan dengan kebutuhan bisnismu.",
    url: "/services/jasa-iklan-facebook",
    keywords: ["meta ads", "facebook ads", "instagram ads", "iklan facebook", "iklan meta"],
    sourceType: "business",
  },
  {
    id: "layanan-konten-sosmed",
    title: "Jasa konten media sosial",
    content:
      "Untuk kebutuhan media sosial, Netmediatop menyediakan jasa pembuatan konten. Kamu bisa membahas jenis konten dan kebutuhan komunikasinya bersama tim.",
    url: "/services/jasa-konten-sosmed",
    keywords: ["konten", "sosmed", "media sosial", "instagram", "social media"],
    sourceType: "business",
  },
  {
    id: "layanan-penulis-artikel",
    title: "Jasa penulis artikel",
    content:
      "Netmediatop menyediakan jasa penulisan artikel untuk blog bisnis. Topik, jumlah tulisan, dan kebutuhan SEO bisa dibicarakan sesuai rencana dan tujuan konten website.",
    url: "/services/penulis-artikel",
    keywords: ["artikel", "penulis", "blog", "konten website", "copywriting"],
    sourceType: "business",
  },
  {
    id: "kontak",
    title: "Kontak Netmediatop",
    content:
      "Kamu bisa konsultasi dengan tim Netmediatop lewat WhatsApp 0823 2918 8998 atau email contact@netmediatop.com.",
    url: "/contact",
    keywords: ["kontak", "hubungi", "whatsapp", "telepon", "email", "konsultasi"],
    sourceType: "business",
  },
];
