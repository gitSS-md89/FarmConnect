// DRAFT — review before publishing. Replace every [bracketed] placeholder.
// These texts are rendered in the app at /legal/privacy and /legal/terms, and the web
// build serves the same pages, so https://<your web domain>/legal/privacy can be used
// as the Privacy Policy URL in Google Play and App Store Connect.

export const LEGAL_UPDATED = '[Date of publication]';
export const CONTACT_EMAIL = '[support@yourdomain.com]';
export const OPERATOR = '[Your name or company], [City, Country]';

export type LegalSection = { heading: string; body: string[] };

export const PRIVACY: LegalSection[] = [
  {
    heading: 'Who we are',
    body: [
      `Farm Hand is operated by ${OPERATOR}. This policy explains what we collect when you use the Farm Hand app and website, why, and the choices you have. Questions: ${CONTACT_EMAIL}.`,
    ],
  },
  {
    heading: 'What we collect',
    body: [
      'Account details: your name, email address and a securely hashed password. If you sign in with Google, we receive your name, email address and profile photo from Google.',
      'Farm records you enter: farms and their locations, produce and stock, buyers and sellers with their contact details, sales, expenses and your currency settings.',
      'Photos you upload: profile photo, background image, farm logo and community post images.',
      'AI assistant: the questions you ask, the replies, and any plant photo you attach for diagnosis.',
      'Community: posts you publish, likes, reports you file and users you block.',
      'Technical data: IP address and basic request logs used for security and rate limiting, and crash reports.',
    ],
  },
  {
    heading: 'How we use it',
    body: [
      'To run the app: show your dashboard, track stock and profit, and keep you signed in.',
      'To answer AI assistant questions: your question, a short summary of your farm data and any attached photo are sent to Google\'s Gemini API to generate a reply. Plant photos are not stored by us after the reply is generated.',
      'To keep the service safe: prevent abuse, enforce rate limits, review reported content and fix bugs.',
      'To contact you about your account, for example password reset codes. We do not send marketing email without your consent.',
      'We do not sell your personal data and we do not show ads.',
    ],
  },
  {
    heading: 'Who we share it with',
    body: [
      'Service providers that process data on our behalf: database hosting (MongoDB Atlas), application hosting ([Render]), image storage ([Cloudflare R2]), AI (Google Gemini API), email delivery ([Resend]) and crash reporting ([Sentry]).',
      'Other Farm Hand users see your community posts, your display name and your profile photo. Your farm, stock, sales and expense records are private to you.',
      'Authorities, if required by law.',
    ],
  },
  {
    heading: 'How long we keep it',
    body: [
      'We keep your data while your account exists. When you delete your account, your profile, farms, records, chat history, posts and uploaded images are deleted immediately from our live systems; backups expire within [30] days.',
    ],
  },
  {
    heading: 'Your choices and rights',
    body: [
      'You can view and edit your data in the app, and delete your account at any time in Settings → Delete account.',
      `You can ask us for a copy of your data or raise a concern by emailing ${CONTACT_EMAIL}. Depending on where you live (for example under India's Digital Personal Data Protection Act or the EU/UK GDPR) you may have further rights, including to correction and to complain to a regulator.`,
    ],
  },
  {
    heading: 'Security',
    body: [
      'Data is encrypted in transit (HTTPS). Passwords are hashed with bcrypt. Access to your records is limited to your account.',
    ],
  },
  {
    heading: 'Children',
    body: ['Farm Hand is not intended for children under [13/18], and we do not knowingly collect their data.'],
  },
  {
    heading: 'Changes',
    body: ['If we change this policy we will update the date below and, for significant changes, tell you in the app.'],
  },
];

export const TERMS: LegalSection[] = [
  {
    heading: 'Using Farm Hand',
    body: [
      `These terms are an agreement between you and ${OPERATOR}. By creating an account you agree to them. You must provide accurate information and keep your password safe.`,
    ],
  },
  {
    heading: 'Community rules',
    body: [
      'There is no tolerance for objectionable content or abusive users. Do not post content that is illegal, hateful, harassing, sexually explicit, violent, spam, or that shares someone else\'s private information.',
      'You can report any post and block any user from the post menu. We review reports and remove content and accounts that break these rules, normally within 24 hours.',
      'You own what you post, and you allow us to display it to other Farm Hand users.',
    ],
  },
  {
    heading: 'AI assistant and advice',
    body: [
      'AI answers, including plant disease diagnosis, are generated automatically and can be wrong. They are general information, not professional agronomic, veterinary, financial or legal advice. Check with a local agricultural expert before using chemicals or making major decisions, and always follow product labels.',
    ],
  },
  {
    heading: 'Your records',
    body: [
      'Currency conversions use approximate reference rates. Totals and profit figures are for your own planning and are not accounting or tax records.',
    ],
  },
  {
    heading: 'Ending your account',
    body: [
      'You can delete your account at any time in Settings. We may suspend accounts that break these terms.',
    ],
  },
  {
    heading: 'Liability',
    body: [
      'The service is provided "as is". To the extent the law allows, we are not liable for indirect losses, lost crops or lost profits arising from use of the app.',
    ],
  },
  {
    heading: 'Contact',
    body: [`Questions about these terms: ${CONTACT_EMAIL}.`],
  },
];
