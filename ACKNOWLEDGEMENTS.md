# Acknowledgements

## Test data

OnkoDICOM's tests use public imaging data. **None of it is in this repository.** CI downloads it from the source
below into the job's workspace, and developers download it the same way, so the data are used but not redistributed.
The credit is kept here so that it travels with the code that uses them. Anything published from these data, such as a
figure, a screenshot, a table of results or a paper, must carry the dataset's citation in place, as each licence and
TCIA's data usage policy require.

Each citation below is the one registered for its DOI, copied from the DOI record and not retyped.

| Dataset | Used for | Obtained from | Licence |
|---|---|---|---|
| DICOMRT Sets | most tests: the RT test data (`test/testdata`) | Zenodo, record 5147737 | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/legalcode) |
| EAY131 (The MATCH Screening Trial), one FDG PET series | SUV tests | NCI Imaging Data Commons, v24 | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/legalcode) |
| ACRIN-FLT-Breast, one FLT PET and one CT series | SUV tests, image fusion geometry tests, and registration checks run locally | NCI Imaging Data Commons, v24 | [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/legalcode) |
| CC-Tumor-Heterogeneity, patient CCTH-A01 (CT, MR and MIM registrations) | image fusion MR/CT checks, run locally | NCI Imaging Data Commons, v24 | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/legalcode) |
| Soft-tissue-Sarcoma, one CT/MR study | image fusion checks, run locally | NCI Imaging Data Commons, v24 | [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/legalcode) |

### Citations

- **DICOMRT Sets.** Miller, A. (2021). *DICOMRT Sets* [Dataset]. Zenodo. https://doi.org/10.5281/ZENODO.5147737.
  Andrew Miller founded the OnkoDICOM project. (Zenodo's record holds his given name only; the surname is added here.)
- **EAY131.** The ECOG-ACRIN Cancer Research Group. (2026). *The MATCH Screening Trial: Targeted Therapy Directed by
  Genetic Testing in Treating Patients With Advanced Refractory Solid Tumors, Lymphomas, or Multiple Myeloma (EAY131)*
  (Version 1) [Dataset]. The Cancer Imaging Archive. https://doi.org/10.7937/C5KE-YX42
- **ACRIN-FLT-Breast.** Kinahan, P., Muzi, M., Bialecki, B., & Coombs, L. (2017). *PHASE II STUDY OF FLUORINE-18
  3'-DEOXY-3'-FLUOROTHYMIDINE (F-18-FLT) IN INVASIVE BREAST CANCER (ACRIN 6688)* (Version 2) [Dataset]. The Cancer
  Imaging Archive. https://doi.org/10.7937/K9/TCIA.2017.OL20ZMXG
- **CC-Tumor-Heterogeneity.** Mayr, N., Yuh, W. T. C., Bowen, S., Harkenrider, M., Knopp, M. V., Lee, E. Y.-P.,
  Leung, E., Lo, S. S., Small Jr., W., & Wolfson, A. H. (2023). *Cervical Cancer - Tumor Heterogeneity: Serial
  Functional and Molecular Imaging Across the Radiation Therapy Course in Advanced Cervical Cancer
  (CC-Tumor-Heterogeneity)* (Version 2) [Dataset]. The Cancer Imaging Archive. https://doi.org/10.7937/ERZ5-QZ59
- **Soft-tissue-Sarcoma.** Vallières, M., Freeman, C. R., Skamene, S. R., & El Naqa, I. (2015). *A radiomics model
  from joint FDG-PET and MRI texture features for the prediction of lung metastases in soft-tissue sarcomas of the
  extremities* (Version 1) [Dataset]. The Cancer Imaging Archive. https://doi.org/10.7937/K9/TCIA.2015.7GO2GSKS
- **NCI Imaging Data Commons**, through which the four TCIA collections were obtained: Fedorov, A., Longabaugh,
  W. J. R., Pot, D., Clunie, D. A., Pieper, S. D., Gibbs, D. L., Bridge, C., Herrmann, M. D., Homeyer, A., Lewis, R.,
  Aerts, H. J. W. L., Krishnaswamy, D., Thiriveedhi, V. K., Ciausu, C., Schacherer, D. P., Bontempi, D., Pihl, T.,
  Wagner, U., Farahani, K., et al. (2023). National Cancer Institute Imaging Data Commons: Toward Transparency,
  Reproducibility, and Scalability in Imaging Artificial Intelligence. *RadioGraphics*, 43(12).
  https://doi.org/10.1148/rg.230180
- **The Cancer Imaging Archive**, where the four TCIA collections are published: Clark, K., Vendt, B., Smith, K.,
  Freymann, J., Kirby, J., Koppel, P., Moore, S., Phillips, S., Maffitt, D., Pringle, M., Tarbox, L., & Prior, F.
  (2013). The Cancer Imaging Archive (TCIA): Maintaining and Operating a Public Information Repository. *Journal of
  Digital Imaging*, 26(6), 1045–1057. https://doi.org/10.1007/s10278-013-9622-7

### Changes

The tests read the data as downloaded. Some write derived files from them, for example structure sets and anonymised
copies, inside the job's workspace, which is discarded with the job. Registration checks displace the images by known
transforms in memory. Nothing derived is kept or published.

### TCIA data usage policy

The four TCIA collections are also subject to TCIA's
[data usage policy](https://www.cancerimagingarchive.net/data-usage-policies-and-restrictions/). In particular, users
must not attempt to identify or contact the research participants, and a publication that uses a dataset cites it as
its collection page directs.
